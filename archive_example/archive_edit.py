"""Learn which members and fields of a ZIP-based recording change in controlled saves."""

import argparse
from copy import copy
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from json_field import differences, parse, replace

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent / "by_example"))
import field_edit

METADATA_LIMIT = 8 * 1024 * 1024


def entries(z):
    members = {item.filename: item for item in z.infolist()}
    if len(members) != len(z.infolist()):
        raise ValueError("Archive contains duplicate member names")
    if any(item.flag_bits & 1 for item in members.values()):
        raise ValueError("Encrypted ZIP members are outside this workflow")
    return members


def checksum(z, item):
    with z.open(item) as f:
        return file_digest(f, "sha256").hexdigest()


def changed_members(before, after):
    with ZipFile(before) as a, ZipFile(after) as b:
        left, right = entries(a), entries(b)
        if left.keys() != right.keys():
            raise ValueError("Controlled pair has different archive members")
        for name, original in left.items():
            revised = right[name]
            if original.file_size == revised.file_size and original.CRC == revised.CRC:
                if checksum(a, original) == checksum(b, revised):
                    continue
            if max(original.file_size, revised.file_size) > METADATA_LIMIT:
                raise ValueError("Changed member exceeds the metadata size limit")
            yield name, a.read(original), b.read(revised)


def json_value(raw):
    probe = raw[3:] if raw.startswith(b"\xef\xbb\xbf") else raw
    probe = probe.lstrip()
    if probe[:1] in (b"[", b"{") and not re.match(rb"^\[[A-Za-z_][\w .-]*\][ \t]*[\r\n]", probe):
        return parse(raw)
    return None


def valid_labels(old, new):
    if any(not isinstance(s, str) or not s or any(ord(c) < 32 for c in s) for s in (old, new)) or old == new:
        raise ValueError("Supply distinct, nonempty labels without control characters")


def fit(examples, noops=()):
    if not examples:
        raise ValueError("At least one controlled rename is required")
    nuisance = set()
    for example in noops:
        for name, x, y in changed_members(example["before"], example["after"]):
            a, b = json_value(x), json_value(y)
            if a is None or b is None:
                raise ValueError("A no-change native save altered an unmodeled binary member")
            nuisance.update((name, p) for p in differences(a, b))
    consistent = None
    raw_examples = {}
    for example in examples:
        old, new = example["old"], example["new"]
        valid_labels(old, new)
        roles = {}
        for name, x, y in changed_members(example["before"], example["after"]):
            a, b = json_value(x), json_value(y)
            if a is None and b is None:
                roles[name] = ("bytes", ())
                raw_examples.setdefault(name, []).append(field_edit.Example(x, y, old, new))
                continue
            if a is None or b is None:
                raise ValueError("Metadata representation differs between the controlled saves")
            changed = []
            for path in differences(a, b):
                target = a.nodes[path] == ("str", old) and b.nodes[path] == ("str", new)
                if (name, path) in nuisance:
                    if target:
                        raise ValueError("A target location also varied in an unchanged save")
                elif target:
                    changed.append(path)
                else:
                    raise ValueError("An unexplained JSON value changed in the controlled rename")
            if changed:
                roles[name] = ("json", tuple(sorted(changed, key=lambda p: json.dumps(list(p), ensure_ascii=True))))
        if not roles:
            raise ValueError("No member showed the supplied rename")
        if consistent is not None and roles != consistent:
            raise ValueError("Controlled examples identify different fields")
        consistent = roles
    members = {}
    for name, (kind, paths) in consistent.items():
        if kind == "bytes":
            members[name] = {"kind": kind, "model": field_edit.fit(raw_examples[name]).to_dict()}
        else:
            members[name] = {"kind": kind, "paths": [list(p) for p in paths]}
    return {"version": 1, "members": members, "example_count": len(examples), "no_change_pairs": len(noops)}


def edit(model, source, destination, old, new):
    valid_labels(old, new)
    if model.get("version") != 1 or not isinstance(model.get("members"), dict) or not model["members"]:
        raise ValueError("Invalid archive edit model")
    source, destination = Path(source), Path(destination)
    with TemporaryDirectory(prefix=".archive-edit-", dir=destination.parent) as t:
        staged = Path(t) / "result.zip"
        expected = {}
        with ZipFile(source) as original, ZipFile(staged, "w", allowZip64=True) as output:
            inventory = entries(original)
            if not model["members"].keys() <= inventory.keys():
                raise ValueError("A learned archive member is absent")
            output.comment = original.comment
            for name, item in inventory.items():
                if name in model["members"]:
                    if item.file_size > METADATA_LIMIT:
                        raise ValueError("Learned member exceeds the supported metadata size")
                    raw, rule = original.read(item), model["members"][name]
                    if rule["kind"] == "json":
                        raw = replace(raw, rule["paths"], old, new)
                    elif rule["kind"] == "bytes":
                        raw = field_edit.apply(field_edit.Model.from_dict(rule["model"]), raw, old, new)
                    else:
                        raise ValueError("Unknown member rule")
                    output.writestr(copy(item), raw)
                    expected[name] = sha256(raw).hexdigest()
                else:
                    h = sha256()
                    with original.open(item) as reader, output.open(copy(item), "w") as writer:
                        while chunk := reader.read(1024 * 1024):
                            h.update(chunk)
                            writer.write(chunk)
                    expected[name] = h.hexdigest()
        with ZipFile(staged) as rebuilt:
            inventory = entries(rebuilt)
            if inventory.keys() != expected.keys() or any(checksum(rebuilt, item) != expected[name]
                                                          for name, item in inventory.items()):
                raise ValueError("Reopened archive differs from the predicted member bytes")
        os.link(staged, destination)
    return {"members_checked": len(expected), "changed": sorted(model["members"]), "member_sha256": expected}


def pairs_from(manifest):
    manifest = Path(manifest)
    data = json.loads(manifest.read_text(encoding="utf-8-sig"))
    def read_paths(rows):
        return [{**r, "before": manifest.parent / r["before"], "after": manifest.parent / r["after"]} for r in rows]
    return read_paths(data["examples"]), read_paths(data.get("noops", []))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    subs = ap.add_subparsers(dest="action", required=True)
    train = subs.add_parser("fit")
    train.add_argument("examples", type=Path)
    train.add_argument("model", type=Path)
    apply = subs.add_parser("apply")
    apply.add_argument("model", type=Path)
    apply.add_argument("source", type=Path)
    apply.add_argument("destination", type=Path)
    apply.add_argument("--old", required=True)
    apply.add_argument("--new", required=True)
    args = ap.parse_args()
    if args.action == "fit":
        result = fit(*pairs_from(args.examples))
        with args.model.open("x", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
            f.write("\n")
        print(f"Learned {len(result['members'])} member(s) from {result['example_count']} example(s)")
    else:
        model = json.loads(args.model.read_text(encoding="utf-8-sig"))
        print(json.dumps(edit(model, args.source, args.destination, args.old, args.new)))


if __name__ == "__main__":
    main()
