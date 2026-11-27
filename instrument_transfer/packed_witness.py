"""Cross-check DSView's native event export against every stored digital bit."""

import argparse
import hashlib
import heapq
import json
from pathlib import Path
import re
import struct
from zipfile import ZipFile

from ds_fields import fields, labels, small


RUNS = re.compile(rb"\x00+|\xff+|[^\x00\xff]")


def edges(archive, members, count, order):
    last = None
    base = 0
    for name in members:
        raw = archive.read(name)
        for match in RUNS.finditer(raw):
            byte = raw[match.start()]
            tick = base + 8 * match.start()
            if tick >= count:
                break
            if byte in (0, 255):
                bit = int(byte == 255)
                if bit != last:
                    yield tick, bit
                    last = bit
                continue
            for i in range(min(8, count - tick)):
                bit = (byte >> (i if order == "lsb" else 7 - i)) & 1
                if bit != last:
                    yield tick + i, bit
                    last = bit
        base += 8 * len(raw)
    if not count <= base < count + 8:
        raise ValueError("Payload size disagrees with the sample count")


def dense_update(digest, word, length, width):
    unit = word.to_bytes(width, "little")
    full, tail = divmod(length, 65536)
    if full:
        block = unit * 65536
        for _ in range(full):
            digest.update(block)
    digest.update(unit * tail)


def read_packed(path, rule, order):
    with ZipFile(path) as archive:
        table = fields(small(archive, rule["text_member"]))
        group = rule["section"]
        cols = labels(table, group, rule["probe_prefix"])
        count = int(table[group, "total samples"][0])
        block_count = int(table[group, "total blocks"][0])
        if count <= 0 or block_count <= 0 or len(cols) != int(table[group, "total probes"][0]):
            raise ValueError("Inconsistent digital geometry")
        names = archive.namelist()
        prefix = rule["numbered_payload_prefix"]
        members = [[f"{prefix}{n}/{i}" for i in range(block_count)] for n, _, _ in cols]
        expected = {n for channel in members for n in channel}
        present = [n for n in names if re.fullmatch(re.escape(prefix) + r"\d+/\d+", n)]
        if set(present) != expected or len(present) != len(expected):
            raise ValueError("Missing, duplicate, or additional waveform blocks")
        def channel_events(channel):
            for tick, bit in edges(archive, members[channel], count, order):
                yield tick, channel, bit
        changes = heapq.merge(*(channel_events(i) for i in range(len(cols))))
        digest = hashlib.sha256()
        rows = hashlib.sha256()
        width = (len(cols) + 7) // 8
        word = 0
        start = None
        nstates = 0
        varying = 0
        for tick, channel, bit in changes:
            if start != tick:
                if start is not None:
                    rows.update(struct.pack("<QQ", start, word))
                    dense_update(digest, word, tick - start, width)
                elif tick != 0:
                    raise ValueError("Digital capture missing its first sample")
                start = tick
                nstates += 1
            mask = 1 << channel
            if bit:
                word |= mask
            else:
                word &= ~mask
            if tick:
                varying |= mask
        if start is None:
            raise ValueError("Empty waveform")
        rows.update(struct.pack("<QQ", start, word))
        dense_update(digest, word, count - start, width)
    return {"names": [n for _, _, n in cols], "native_sample_count": count,
            "initial_plus_changes": nstates, "last_change_tick": start,
            "all_packed_sample_words_sha256": digest.hexdigest(),
            "transition_ticks_and_words_sha256": rows.hexdigest(),
            "varying_columns": [i for i in range(len(cols)) if varying & (1 << i)]}


def checks(packed, native):
    return {k: v == native[k] for k, v in packed.items() if k != "last_change_tick"}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("recording", type=Path)
    p.add_argument("--order", choices=["lsb", "msb"], default="lsb")
    p.add_argument("--recipe", type=Path, default=Path(__file__).parent/"evidence/revision-rule.json")
    a = p.parse_args()
    print(json.dumps(read_packed(a.recording, json.loads(a.recipe.read_text()), a.order), indent=2))
