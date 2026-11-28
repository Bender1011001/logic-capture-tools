"""Compare channel names, digital samples and timing in DSView or Saleae Logic 2 recordings."""

import argparse
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
from fractions import Fraction
from heapq import merge
import json
import os
from pathlib import Path
import re
import sys
import zlib
from zipfile import BadZipFile, ZipFile

from ds_fields import fields, small
from archive_edit import entries
from saleae_capture import SaleaeCapture


CHUNK_BYTES = 32 * 1024
NONZERO = re.compile(rb"[^\x00]")
POSITIONS = [tuple(bit for bit in range(8) if value & (1 << bit)) for value in range(256)]


def rate_hz(text):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kMGT]?)Hz", text)
    if match is None:
        raise ValueError(f"Unsupported sampling rate {text!r}")
    scale = {"": 1, "k": 1000, "M": 10**6, "G": 10**9, "T": 10**12}
    rate = Fraction(match[1]) * scale[match[2]]
    if rate <= 0 or rate.denominator != 1:
        raise ValueError("Expected a positive whole number of samples per second")
    return int(rate)


def check_names(archive, names):
    session = json.loads(small(archive, "session"))
    rows = session.get("channel") if isinstance(session, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Missing session channel list")
    column = "index" if any("index" in row for row in rows) else "view_index"
    for pin, name in names.items():
        matches = [r.get("name") for r in rows if type(r.get(column)) is int and r[column] == pin]
        if matches != [name]:
            raise ValueError(f"D{pin} header name {name!r} disagrees with its session channel {matches!r}")


def packed_chunks(archive, members):
    """Yield fixed-size logical windows, including when ZIP block boundaries differ."""
    pending = bytearray()
    for member in members:
        with archive.open(member) as stream:
            while piece := stream.read(CHUNK_BYTES - len(pending)):
                pending.extend(piece)
                if len(pending) == CHUNK_BYTES:
                    yield bytes(pending)
                    pending.clear()
    if pending:
        yield bytes(pending)


@dataclass
class Capture:
    path: Path
    archive: ZipFile
    names: dict
    members: dict
    rate: int
    declared: int
    stored: int
    trigger: int | None
    time_ms: int | None

    @classmethod
    def read(cls, path, archive):
        files = entries(archive)
        header = fields(small(archive, "header"))
        if header["version", "version"][0] not in {"2", "3"} or header["header", "device mode"][0] != "0":
            raise ValueError("Supported inputs are DSView version 2 or 3 digital logic captures")
        h = {key: v[0] for (section, key), v in header.items() if section == "header"}
        names = {}
        for key, value in h.items():
            match = re.fullmatch(r"probe([0-9]+)", key)
            if match:
                pin = int(match[1])
                if key != f"probe{pin}" or pin in names:
                    raise ValueError("Ambiguous physical channel in header")
                names[pin] = value
        blocks, declared = int(h["total blocks"]), int(h["total samples"])
        if not names or len(names) != int(h["total probes"]) or blocks < 1 or declared < 1:
            raise ValueError("Inconsistent digital acquisition geometry")
        check_names(archive, names)
        indexed = defaultdict(dict)
        for name, member in files.items():
            if not name.startswith("L-") or member.is_dir():
                continue
            match = re.fullmatch(r"L-([0-9]+)/([0-9]+)", name)
            if not match:
                raise ValueError(f"Invalid waveform member {name!r}")
            pin, index = map(int, match.groups())
            if name != f"L-{pin}/{index}" or pin not in names or index >= blocks:
                raise ValueError(f"Unexpected waveform member {name!r}")
            indexed[pin][index] = member
        if any(len(indexed[pin]) != blocks for pin in names):
            raise ValueError("Missing waveform block for a recorded channel")
        members = {pin: [indexed[pin][i] for i in range(blocks)] for pin in names}
        capacities = {8 * sum(member.file_size for member in group) for group in members.values()}
        if len(capacities) != 1 or 0 in capacities:
            raise ValueError("Recorded channels have different or empty stored extents")
        capacity = capacities.pop()
        if capacity - declared >= 8:
            raise ValueError("Stored waveform extends past the declared capture by at least one full byte")
        trigger = int(h["trigger pos"]) if "trigger pos" in h else None
        if trigger is not None and trigger < 0:
            raise ValueError("Negative trigger sample index")
        time_ms = int(h["trigger time"]) if "trigger time" in h else None
        return cls(path, archive, names, members, rate_hz(h["samplerate"]), declared,
                   min(capacity, declared), trigger, time_ms)

    def summary(self):
        return {"file": str(self.path), "channels": [{"pin": pin, "name": self.names[pin]} for pin in sorted(self.names)],
                "stored_samples": self.stored, "declared_samples": self.declared,
                "sample_rate_hz": self.rate, "trigger_sample": self.trigger, "trigger_time_ms": self.time_ms}


def positions(mask, limit):
    """Enumerate set-bit indices without a large integer shift per reported bit."""
    if not mask or limit == 0:
        return
    raw = mask.to_bytes((mask.bit_length() + 7) // 8, "little")
    emitted = 0
    for match in NONZERO.finditer(raw):
        offset = match.start()
        for bit in POSITIONS[raw[offset]]:
            yield 8 * offset + bit
            emitted += 1
            if emitted == limit:
                return


class Runs:
    """Count every set bit and maximal run. Retain only the requested locations."""

    def __init__(self):
        self.samples = self.count = 0
        self.intervals = []
        self.continues = False

    def add(self, mask, base, width, limit):
        if not mask:
            self.continues = False
            return
        starts = mask & ~(mask << 1)
        ends = mask & ~(mask >> 1)
        if self.continues and mask & 1:
            if self.intervals and self.intervals[-1][1] == base:
                self.intervals[-1][1] = base + (ends & -ends).bit_length()
            starts &= ~1
            ends &= ends - 1
        self.samples += mask.bit_count()
        self.count += starts.bit_count()
        remaining = None if limit is None else limit - len(self.intervals)
        for start, end in zip(positions(starts, remaining), positions(ends, remaining)):
            self.intervals.append([base + start, base + end + 1])
        self.continues = bool((mask >> (width - 1)) & 1)


def ns(tick, rate):
    return str(Fraction(tick * 1_000_000_000, rate))


def timeline(count, before, after, old_origin, new_origin):
    """Find exactly which shared ticks change time on two uniform sample clocks."""
    if old_origin is None or new_origin is None:
        return None
    if before.rate == after.rate:
        ranges = [] if old_origin == new_origin else [[0, count]]
    else:
        fixed, remainder = divmod(old_origin * after.rate - new_origin * before.rate, after.rate - before.rate)
        ranges = [[0, int(fixed)], [int(fixed) + 1, count]] if remainder == 0 and 0 <= fixed < count else [[0, count]]
    ranges = [[a, b] for a, b in ranges if a < b]
    return {"changed_samples": sum(b - a for a, b in ranges), "ranges": ranges}


class LaneDiff:
    def __init__(self, limit):
        self.limit = limit
        self.up, self.down = Runs(), Runs()
        self.previous_a = self.previous_b = 0
        self.added = self.removed = self.reversed = self.retimed = self.affected = 0
        self.edges = []

    def add(self, a, b, base, width, valid, rates_differ):
        difference = a ^ b
        self.up.add(difference & b, base, width, self.limit)
        self.down.add(difference & a, base, width, self.limit)
        edges_a = (a ^ (a << 1 | self.previous_a)) & valid
        edges_b = (b ^ (b << 1 | self.previous_b)) & valid
        if base == 0:
            edges_a &= ~1
            edges_b &= ~1
        self.previous_a = (a >> (width - 1)) & 1
        self.previous_b = (b >> (width - 1)) & 1
        common = edges_a & edges_b
        opposite = common & difference
        retimed = common if rates_differ else 0
        changed = (edges_a ^ edges_b) | opposite | retimed
        self.added += (edges_b & ~edges_a).bit_count()
        self.removed += (edges_a & ~edges_b).bit_count()
        self.reversed += opposite.bit_count()
        self.retimed += retimed.bit_count()
        self.affected += changed.bit_count()
        remaining = None if self.limit is None else self.limit - len(self.edges)
        if changed and remaining != 0:
            size = (width + 7) // 8
            # Local byte lookup keeps exhaustive, high-activity reports linear in their output.
            levels_a, levels_b, bits_a, bits_b = (value.to_bytes(size, "little") for value in (a, b, edges_a, edges_b))
            for idx in positions(changed, remaining):
                byte, bit = divmod(idx, 8)
                flag = 1 << bit
                old = int(bool(levels_a[byte] & flag)) if bits_a[byte] & flag else None
                new = int(bool(levels_b[byte] & flag)) if bits_b[byte] & flag else None
                self.edges.append((base + idx, old, new))
        return difference

    def report(self, before, after):
        intervals = sorted([(a, b, 0, 1) for a, b in self.up.intervals] +
                           [(a, b, 1, 0) for a, b in self.down.intervals])
        records = [{"start": a, "stop": b, "before": old, "after": new,
                    "before_elapsed_ns": [ns(a, before.rate), ns(b, before.rate)],
                    "after_elapsed_ns": [ns(a, after.rate), ns(b, after.rate)]}
                   for a, b, old, new in intervals[:self.limit]]
        edges = [{"sample": i, "before": None if a is None else ("rising" if a else "falling"),
                  "after": None if b is None else ("rising" if b else "falling"),
                  "before_elapsed_ns": ns(i, before.rate) if a is not None else None,
                  "after_elapsed_ns": ns(i, after.rate) if b is not None else None} for i, a, b in self.edges]
        count = self.up.count + self.down.count
        return {"changed_values": self.up.samples + self.down.samples, "range_count": count,
                "ranges": records, "ranges_omitted": count - len(records),
                "transitions": {"added": self.added, "removed": self.removed, "reversed": self.reversed,
                                "same_index_different_elapsed_time": self.retimed, "affected_indices": self.affected,
                                "events": edges, "events_omitted": self.affected - len(edges)}}


def tail(common, count):
    return [common, count] if count > common else None


def dense_differences(before, after, shared, common, limit):
    changed_instants = 0
    lanes = {p: LaneDiff(limit) for p in shared}
    with ExitStack() as stack:
        readers = []
        for capture in (before, after):
            streams = {p: packed_chunks(capture.archive, members) for p, members in capture.members.items()}
            for stream in streams.values():
                stack.callback(stream.close)
            readers.append(streams)
        for base in range(0, max(before.stored, after.stored), CHUNK_BYTES * 8):
            windows = []
            for capture, streams in zip((before, after), readers):
                expected_bytes = (min(CHUNK_BYTES * 8, max(0, capture.stored - base)) + 7) // 8
                window = {p: next(stream, b"") for p, stream in streams.items()}
                if any(len(data) != expected_bytes for data in window.values()):
                    raise ValueError(f"Truncated or inconsistent waveform window in {capture.path}")
                windows.append(window)
            width = min(CHUNK_BYTES * 8, common - base)
            if width <= 0:
                continue
            valid = (1 << width) - 1
            any_difference = 0
            for p in shared:
                a = int.from_bytes(windows[0][p], "little") & valid
                b = int.from_bytes(windows[1][p], "little") & valid
                any_difference |= lanes[p].add(a, b, base, width, valid, before.rate != after.rate)
            changed_instants += any_difference.bit_count()
        # Finish every waveform stream, including one-sided channels and tails, before accepting its CRC.
        for streams in readers:
            if any(next(stream, None) is not None for stream in streams.values()):
                raise ValueError("Unexpected waveform beyond the declared extent")
    return {str(p): lane.report(before, after) for p, lane in lanes.items()}, changed_instants


SALEAE_AXES = {"relative_to_acquisition_start": "acquisition", "absolute_utc": "unix",
               "relative_to_trigger": "trigger", "logic_export_time": "logic_export"}


def saleae_grids(before, after, count):
    old, new = before.time_origins(), after.time_origins()
    return {axis: timeline(count, before, after, origin, new[axis]) for axis, origin in old.items()}


def sparse_intervals(left, right, diff, common, grids, extra_counts):
    # Merge only the measured transitions. A constant span may cover billions of samples.
    ai = bi = 0
    a, b = left.initial, right.initial
    at = 0
    while at < common:
        ai_tick = left.edges[ai] if ai < len(left.edges) else common
        bi_tick = right.edges[bi] if bi < len(right.edges) else common
        tick = min(ai_tick, bi_tick, common)
        if a != b:
            series = diff.up if b else diff.down
            series.samples += tick - at
            series.count += 1
            if diff.limit is None or len(series.intervals) < diff.limit:
                series.intervals.append([at, tick])
            yield at, tick
        if tick == common:
            return
        old_edge = new_edge = None
        if tick == ai_tick:
            ai += 1
            a ^= 1
            old_edge = a
        if tick == bi_tick:
            bi += 1
            b ^= 1
            new_edge = b
        both = old_edge is not None and new_edge is not None
        retimed = both and left.rate != right.rate
        other_time_changed = False
        if both:
            for axis in SALEAE_AXES:
                if grids[axis] is not None and any(lo <= tick < hi for lo, hi in grids[axis]["ranges"]):
                    extra_counts[axis] += 1
                    other_time_changed = True
        if old_edge != new_edge or retimed or other_time_changed:
            diff.affected += 1
            diff.added += old_edge is None
            diff.removed += new_edge is None
            diff.reversed += old_edge is not None and new_edge is not None and a != b
            diff.retimed += retimed
            if diff.limit is None or len(diff.edges) < diff.limit:
                diff.edges.append((tick, old_edge, new_edge))
        at = tick


def sparse_differences(before, after, shared, common, limit, grids):
    lanes = {p: LaneDiff(limit) for p in shared}
    counts = {p: {axis: None if grids[axis] is None else 0 for axis in SALEAE_AXES} for p in shared}
    streams = [sparse_intervals(before.lanes[p], after.lanes[p], lanes[p], common, grids, counts[p]) for p in shared]
    covered = changed_instants = 0
    for start, stop in merge(*streams):
        changed_instants += max(0, stop - max(start, covered))
        covered = max(covered, stop)
    channels = {}
    for p, lane in lanes.items():
        result = lane.report(before, after)
        result["transitions"]["same_index_changed_time"] = counts[p]
        for side, capture in (("before", before), ("after", after)):
            origins = capture.time_origins()
            for axis, label in SALEAE_AXES.items():
                anchor = origins[axis]
                key = side + "_" + label + "_ns"
                for row in result["ranges"]:
                    row[key] = None if anchor is None else [ns(row[k] - anchor, capture.rate) for k in ("start", "stop")]
                for event in result["transitions"]["events"]:
                    event[key] = None if anchor is None or event[side] is None else ns(event["sample"] - anchor, capture.rate)
        channels[str(p)] = result
    return channels, changed_instants


def compare(before, after, limit):
    saleae = isinstance(before, SaleaeCapture)
    if saleae != isinstance(after, SaleaeCapture):
        raise ValueError("Choose two captures from the same recording format")
    left, right = before.summary(), after.summary()
    metadata = {k: {"before": v, "after": right[k]} for k, v in left.items()
                if k not in ("file", "channels") and v != right[k]}
    for key, change in metadata.items():
        a, b = change["before"], change["after"]
        if a is None or b is None or isinstance(a, dict) or isinstance(b, dict):
            continue
        if isinstance(a, int) and isinstance(b, int):
            change["delta"] = b - a
        elif key in ("trigger_sample", "capture_start_unix_ns"):
            change["delta"] = str(Fraction(b) - Fraction(a))
    old_pins, new_pins = set(before.names), set(after.names)
    shared = sorted(old_pins & new_pins)
    names = [{"pin": p, "before": before.names.get(p), "after": after.names.get(p)}
             for p in sorted(old_pins | new_pins) if before.names.get(p) != after.names.get(p)]
    common = min(before.stored, after.stored)
    if saleae:
        timing = saleae_grids(before, after, common)
        channels, changed_instants = sparse_differences(before, after, shared, common, limit, timing)
        cropped = False
    else:
        channels, changed_instants = dense_differences(before, after, shared, common, limit)
        cropped = before.stored < before.declared or after.stored < after.declared
        timing = {"elapsed_from_first_stored_sample": timeline(common, before, after, 0, 0),
                  "relative_to_trigger": None if cropped else timeline(common, before, after, before.trigger, after.trigger)}
    if timing["relative_to_trigger"] is None:
        timing["trigger_grid_unavailable"] = ("stored excerpt start in the original acquisition is unknown"
                                              if cropped else "trigger position absent")
    scope = {}
    if saleae and (before.analog_pins or after.analog_pins):
        scope["excluded_analog_pins"] = {"before": before.analog_pins, "after": after.analog_pins}
    return {"schema": "saleae-digital-diff/1" if saleae else "dsview-digital-diff/1", **scope,
            "status": "different" if names or metadata or changed_instants else "match",
            "before": left, "after": right, "name_changes": names, "acquisition_changes": metadata,
            "samples": {"compared_per_shared_channel": common, "shared_pins": shared,
                        "before_only_pins": sorted(old_pins - new_pins), "after_only_pins": sorted(new_pins - old_pins),
                        "before_only_interval": tail(common, before.stored), "after_only_interval": tail(common, after.stored),
                        "changed_instants": changed_instants, "changed_channel_values": sum(v["changed_values"] for v in channels.values())},
            "time_grids": timing, "channels": channels}


def read_capture(path, archive, digital_only=False):
    names = archive.namelist()
    if "meta.json" in names and "header" not in names:
        return SaleaeCapture.read(path, archive, digital_only)
    return Capture.read(path, archive)


def compare_files(before, after, limit=8, *, digital_only=False):
    if limit is not None and limit < 0:
        raise ValueError("Detail limit must be nonnegative")
    with ExitStack() as stack:
        captures, handles = [], []
        for path in (before, after):
            try:
                raw = stack.enter_context(Path(path).open("rb"))
                initial = os.fstat(raw.fileno())
                handles.append((raw, initial))
                if Path(path).suffix.lower() == ".logicdata":
                    raise ValueError("This is a legacy Logic 1 recording. The Saleae reader supports Logic 2 .sal files.")
                archive = stack.enter_context(ZipFile(raw))
                captures.append(read_capture(path, archive, digital_only))
            except (OSError, KeyError, ValueError, TypeError, AttributeError, BadZipFile, RuntimeError) as exc:
                raise ValueError(f"{path}: {exc}") from exc
        result = compare(*captures, limit)
        for raw, initial in handles:
            final = os.fstat(raw.fileno())
            if (initial.st_size, initial.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
                raise ValueError(f"Recording changed during comparison: {raw.name}")
        return result


def display(report):
    s = report["samples"]
    print(f'{report["status"].upper()} for recorded digital names, samples and acquisition timing')
    print(f'{report["before"]["file"]} -> {report["after"]["file"]}')
    if "excluded_analog_pins" in report:
        for side, pins in report["excluded_analog_pins"].items():
            print(f'  {side} analog channels outside this digital comparison: {", ".join("A" + str(p) for p in pins)}')
    for row in report["name_changes"]:
        print(f'  D{row["pin"]} name   {row["before"]!r} -> {row["after"]!r}')
    for field, pair in report["acquisition_changes"].items():
        delta = ""
        if "delta" in pair:
            value = pair["delta"]
            delta = f' ({value:+,})' if isinstance(value, int) else f' ({value})'
        print(f'  {field}   {pair["before"]} -> {pair["after"]}{delta}')
    print(f'{s["changed_channel_values"]:,} changed channel values at {s["changed_instants"]:,} distinct sample instants '
          f'over {s["compared_per_shared_channel"]:,} shared indices on {len(s["shared_pins"])} common channels.')
    for side in ("before", "after"):
        if s[side + "_only_pins"]:
            print(f'  Channels present only {side}: {s[side + "_only_pins"]}')
        if interval := s[side + "_only_interval"]:
            print(f'  Sample indices present only {side}: [{interval[0]}, {interval[1]})')
    for axis, grid in report["time_grids"].items():
        if axis == "trigger_grid_unavailable":
            continue
        if grid is None:
            reason = report["time_grids"].get("trigger_grid_unavailable", "unsupported or absent reference")
            print(f'  {axis}: {reason if axis == "relative_to_trigger" else "unsupported or absent Logic time reference"}')
        elif grid["changed_samples"]:
            spans = ", ".join(f"[{lo}, {hi})" for lo, hi in grid["ranges"])
            print(f'  {axis}: timestamps changed at {grid["changed_samples"]:,} indices {spans}')
    for pin, lane in report["channels"].items():
        edges = lane["transitions"]
        if not lane["changed_values"] and not edges["affected_indices"]:
            continue
        print(f'  D{pin}   {lane["changed_values"]:,} changed sample values in {lane["range_count"]:,} ranges')
        for row in lane["ranges"]:
            old, new = row["before_elapsed_ns"], row["after_elapsed_ns"]
            times = f'[{old[0]}, {old[1]})'
            if old != new:
                times += f' -> [{new[0]}, {new[1]})'
            print(f'    [{row["start"]}, {row["stop"]})   {row["before"]} -> {row["after"]}   elapsed {times} ns')
        if lane["ranges_omitted"]:
            print(f'    {lane["ranges_omitted"]:,} further ranges')
        print(f'    Transitions   {edges["removed"]:,} removed, {edges["added"]:,} added, {edges["reversed"]:,} reversed, '
              f'{edges["same_index_different_elapsed_time"]:,} at a different elapsed time')
        if "same_index_changed_time" in edges:
            for axis, count in edges["same_index_changed_time"].items():
                if count:
                    print(f'      {count:,} transitions at the same index changed time on {axis}')
        for row in edges["events"]:
            a = "none" if row["before"] is None else f'{row["before"]} at {row["before_elapsed_ns"]} ns'
            b = "none" if row["after"] is None else f'{row["after"]} at {row["after_elapsed_ns"]} ns'
            print(f'      sample {row["sample"]}   {a} -> {b}')
            if "before_acquisition_ns" in row and (report["before"]["first_acquisition_sample"] or report["after"]["first_acquisition_sample"]):
                print(f'        acquisition time (ns)   {row["before_acquisition_ns"]} -> {row["after_acquisition_ns"]}')
        if edges["events_omitted"]:
            print(f'      {edges["events_omitted"]:,} further edge indices')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["--spi"]:
        from spi_inference import main as spi_main
        return spi_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__, epilog="Use --spi --help to learn or predict SPI words.")
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--json", action="store_true", help="emit a machine-readable report")
    parser.add_argument("--digital-only", action="store_true", help="compare only the digital inputs of a mixed Saleae recording")
    detail = parser.add_mutually_exclusive_group()
    detail.add_argument("--limit", type=int, default=8, help="sample ranges and edge indices shown per channel (default 8)")
    detail.add_argument("--all", action="store_true", help="list every changed range and edge index")
    args = parser.parse_args(argv)
    try:
        report = compare_files(args.before, args.after, None if args.all else args.limit, digital_only=args.digital_only)
    except (ValueError, KeyError, OSError, EOFError, BadZipFile, RuntimeError, zlib.error) as exc:
        if args.json:
            family = {p.suffix.lower() for p in (args.before, args.after)}
            schema = "saleae-digital-diff/1" if family <= {".sal", ".logicdata"} else (
                "dsview-digital-diff/1" if family == {".dsl"} else "recording-diff/1")
            print(json.dumps({"schema": schema, "status": "error", "error": str(exc)}))
        else:
            print(f"Comparison failed: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=True))
    else:
        display(report)
    return int(report["status"] == "different")


if __name__ == "__main__":
    sys.exit(main())
