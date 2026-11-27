"""Apply a learned rename through 7-Zip and certify the compressed payload of every untouched member."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import struct
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from archive_edit import METADATA_LIMIT, entries, field_edit, valid_labels
from json_field import replace
from relational import resolve


def raw_signature(file, info):
    file.seek(info.header_offset)
    fixed = file.read(30)
    if len(fixed) != 30 or fixed[:4] != b"PK\x03\x04":
        raise ValueError("Cannot find the local member header")
    method = struct.unpack_from("<H", fixed, 8)[0]
    flag = struct.unpack_from("<H", fixed, 6)[0]
    name_size, extra_size = struct.unpack_from("<HH", fixed, 26)
    if method != info.compress_type or (flag & 1):
        raise ValueError("Unexpected local compression type or encrypted member")
    start = info.header_offset + 30 + name_size + extra_size
    file.seek(start)
    h = sha256()
    remaining = info.compress_size
    while remaining:
        chunk = file.read(min(remaining, 1024 * 1024))
        if not chunk:
            raise ValueError("Truncated compressed member")
        h.update(chunk)
        remaining -= len(chunk)
    return {"method": method, "compressed_bytes": info.compress_size, "decoded_bytes": info.file_size,
            "crc32": info.CRC, "compressed_sha256": h.hexdigest()}, start


def safe_member(name):
    path = PurePosixPath(name)
    if (not name or "\\" in name or path.is_absolute() or any(v in ("", ".", "..") for v in name.split("/"))
            or ":" in name or name.startswith(("-", "@"))):
        raise ValueError("The update backend requires a regular relative member name")
    return path


def replacement_bytes(model, source, old, new):
    valid_labels(old, new)
    if model.get("selection") == "minimum recorded integer":
        model = resolve(model, source, old)
    if model.get("version") != 1 or not isinstance(model.get("members"), dict) or not model["members"]:
        raise ValueError("Unrecognized archive model")
    updates = {}
    with ZipFile(source) as z:
        available = entries(z)
        for name, rule in model["members"].items():
            safe_member(name)
            if name not in available or available[name].file_size > METADATA_LIMIT:
                raise ValueError("Missing or unsupported learned metadata")
            raw = z.read(available[name])
            if rule["kind"] == "json":
                updates[name] = replace(raw, rule["paths"], old, new)
            elif rule["kind"] == "bytes":
                updates[name] = field_edit.apply(field_edit.Model.from_dict(rule["model"]), raw, old, new)
            else:
                raise ValueError("Unsupported rule kind")
    return updates


def certify(original, revised, updates):
    unchanged, moved, metadata_changes = {}, {}, {}
    with ZipFile(original) as before, ZipFile(revised) as after, original.open("rb") as a, revised.open("rb") as b:
        left, right = entries(before), entries(after)
        if left.keys() != right.keys() or before.comment != after.comment:
            raise ValueError("Archive membership or comment changed")
        for name in left:
            if name in updates:
                if after.read(right[name]) != updates[name]:
                    raise ValueError("Saved metadata differs from the predicted edit")
                continue
            x, old_start = raw_signature(a, left[name])
            y, new_start = raw_signature(b, right[name])
            if x != y:
                raise ValueError(f"Unchanged member was rewritten: {name}")
            unchanged[name] = x
            differing = [k for k in ("date_time", "comment", "extra", "external_attr", "internal_attr")
                         if getattr(left[name], k) != getattr(right[name], k)]
            if differing:
                metadata_changes[name] = differing
            if old_start != new_start:
                moved[name] = [old_start, new_start]
    return {"changed": sorted(updates), "unchanged_members": len(unchanged), "unchanged_physical_offsets_moved": moved,
            "unchanged_compressed_bytes": sum(x["compressed_bytes"] for x in unchanged.values()),
            "unchanged_decoded_bytes": sum(x["decoded_bytes"] for x in unchanged.values()), "compressed_members": unchanged,
            "unchanged_member_zip_metadata_differences": metadata_changes}


def apply(model, source, destination, old, new, sevenzip=None):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    exe = sevenzip or shutil.which("7zz") or shutil.which("7z")
    if not exe:
        raise ValueError("Install the standard 7-Zip command line or pass --sevenzip")
    replacements = replacement_bytes(model, source, old, new)
    with TemporaryDirectory(prefix=".recording-update-", dir=destination.parent) as t:
        directory = Path(t)
        staging = directory / "result.zip"
        material = directory / "members"
        material.mkdir()
        shutil.copyfile(source, staging)
        for member, data in replacements.items():
            write_path = material.joinpath(*safe_member(member).parts)
            write_path.parent.mkdir(parents=True, exist_ok=True)
            write_path.write_bytes(data)
        process = subprocess.run([exe, "a", "-tzip", "-y", "-bd", "-bb0", "-spd", str(staging), "--", *sorted(replacements)],
                                 cwd=material, capture_output=True, timeout=600)
        if process.returncode:
            raise ValueError("7-Zip could not update the listed members: " +
                             (process.stderr + process.stdout)[-600:].decode(errors="replace"))
        receipt = certify(source, staging, replacements)
        os.link(staging, destination)
        return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--old", required=True)
    parser.add_argument("--new", required=True)
    parser.add_argument("--sevenzip")
    options = parser.parse_args()
    model = json.loads(options.model.read_text())
    print(json.dumps(apply(model.get("model", model), options.source, options.destination,
                           options.old, options.new, options.sevenzip)))
