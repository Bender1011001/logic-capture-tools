"""Regression tests for physical pin matching, sample geometry and exact time differences."""

from fractions import Fraction
from itertools import groupby
import json
from pathlib import Path
import random
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import BadZipFile, ZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "instrument_transfer"))
import recording_compare as tool


def fixture(path, signals, *, names=None, mirror=None, clock="3 MHz", declared=None, trigger=0,
            time_ms=-28_800_000, splits=(), padding=0, mode=0, omit=None):
    names = names or {p: f"Pin {p}" for p in signals}
    count = len(next(iter(signals.values())))
    header = ["[version]", "version = 3", "[header]", f"device mode = {mode}",
              f"total blocks = {len(splits) + 1}", f"total probes = {len(signals)}",
              f"total samples = {count if declared is None else declared}", f"samplerate = {clock}"]
    if trigger is not None:
        header.append(f"trigger pos = {trigger}")
    if time_ms is not None:
        header.append(f"trigger time = {time_ms}")
    header.extend(f"probe{pin} = {name}" for pin, name in names.items())
    rows = [{"index": p, "name": (mirror or names)[p]} for p in reversed(signals)]
    with ZipFile(path, "w") as z:
        z.writestr("header", "\n".join(header) + "\n")
        z.writestr("session", json.dumps({"channel": rows}))
        for pin, levels in signals.items():
            data = bytearray([255 if padding else 0] * ((count + 7) // 8))
            for i, bit in enumerate(levels):
                flag = 1 << (i % 8)
                data[i // 8] = (data[i // 8] & ~flag) | (bit * flag)
            start = 0
            for index, end in enumerate((*splits, len(data))):
                name = f"L-{pin}/{index}"
                if name != omit:
                    z.writestr(name, data[start:end])
                start = end
    return path


def expected_levels(a, b):
    out, offset = [], 0
    for (old, new), group in groupby(zip(a, b)):
        stop = offset + sum(1 for _ in group)
        if old != new:
            out.append((offset, stop, old, new))
        offset = stop
    return out


def ranges_for(report, pin):
    return [(r["start"], r["stop"], r["before"], r["after"]) for r in report["channels"][str(pin)]["ranges"]]


class CompareTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.a = Path(folder.name) / "a.dsl"
        self.b = Path(folder.name) / "b.dsl"

    def test_all_bounded_and_exhaustive_ranges_and_transitions(self):
        rng = random.Random(276144)
        for count in (1, 7, 8, 19, 65, 127):
            a = {p: [rng.randrange(2) for _ in range(count)] for p in (2, 11)}
            b = {p: [rng.randrange(2) for _ in range(count)] for p in (11, 2)}
            fixture(self.a, a)
            fixture(self.b, b, clock="5 MHz", splits=(1,) if count > 8 else ())
            for limit in (0, 1, 3, None):
                with self.subTest(count=count, limit=limit), patch.object(tool, "CHUNK_BYTES", 2):
                    report = tool.compare_files(self.a, self.b, limit)
                    global_ticks = {i for p in a for i, (x, y) in enumerate(zip(a[p], b[p])) if x != y}
                    self.assertEqual(report["samples"]["changed_instants"], len(global_ticks))
                    for pin in a:
                        lane = report["channels"][str(pin)]
                        ranges = expected_levels(a[pin], b[pin])
                        self.assertEqual(lane["range_count"], len(ranges))
                        self.assertEqual(lane["changed_values"], sum(e - s for s, e, _, _ in ranges))
                        self.assertEqual(ranges_for(report, pin), ranges[:limit])
                        self.assertEqual(lane["ranges_omitted"], len(ranges) - len(ranges[:limit]))
                        edges = []
                        for i in range(1, count):
                            ea = a[pin][i] != a[pin][i-1]
                            eb = b[pin][i] != b[pin][i-1]
                            if ea or eb:
                                edges.append((i, ("rising" if a[pin][i] else "falling") if ea else None,
                                              ("rising" if b[pin][i] else "falling") if eb else None))
                        found = lane["transitions"]
                        self.assertEqual(found["affected_indices"], len(edges))
                        self.assertEqual([(r["sample"], r["before"], r["after"]) for r in found["events"]], edges[:limit])
                        self.assertEqual(found["same_index_different_elapsed_time"], sum(x is not None and y is not None for _, x, y in edges))

    def test_reblocking_padding_and_label_swaps(self):
        signals = {5: ([0, 1] * 37)[:73], 6: ([1, 0] * 37)[:73]}
        fixture(self.a, signals, splits=(3,), padding=1)
        fixture(self.b, signals, splits=(1, 8))
        self.assertEqual(tool.compare_files(self.a, self.b)["status"], "match")
        fixture(self.b, signals, names={5: "Pin 6", 6: "Pin 5"})
        report = tool.compare_files(self.a, self.b)
        self.assertEqual([r["pin"] for r in report["name_changes"]], [5, 6])
        self.assertEqual(report["samples"]["changed_channel_values"], 0)

    def test_one_sided_samples_channels_and_missing_time(self):
        fixture(self.a, {4: [0] * 20, 5: [1] * 20}, trigger=None, time_ms=None)
        fixture(self.b, {4: [0] * 9, 6: [1] * 9}, time_ms=0)
        report = tool.compare_files(self.a, self.b)
        self.assertEqual(report["samples"]["before_only_interval"], [9, 20])
        self.assertEqual(report["samples"]["before_only_pins"], [5])
        self.assertEqual(report["samples"]["after_only_pins"], [6])
        self.assertEqual(report["samples"]["changed_channel_values"], 0)
        self.assertIsNone(report["time_grids"]["relative_to_trigger"])
        self.assertEqual(report["acquisition_changes"]["trigger_time_ms"], {"before": None, "after": 0})
        fixture(self.a, {4: [0] * 12})
        fixture(self.b, {10: [0] * 20})
        report = tool.compare_files(self.a, self.b)
        self.assertEqual(report["channels"], {})
        self.assertEqual(report["status"], "different")

    def test_exact_rational_timing_and_one_coincident_interior_tick(self):
        fixture(self.a, {9: [0, 1] * 12}, clock="3 MHz", trigger=5)
        fixture(self.b, {9: [0, 1] * 12}, clock="6 MHz", trigger=2, time_ms=-28_801_000)
        report = tool.compare_files(self.a, self.b, None)
        self.assertEqual(report["time_grids"]["relative_to_trigger"], {"changed_samples": 23, "ranges": [[0, 8], [9, 24]]})
        self.assertEqual(report["time_grids"]["elapsed_from_first_stored_sample"]["ranges"], [[1, 24]])
        e = report["channels"]["9"]["transitions"]["events"][0]
        self.assertEqual((Fraction(e["before_elapsed_ns"]), Fraction(e["after_elapsed_ns"])), (Fraction(1000, 3), Fraction(500, 3)))
        self.assertEqual(report["acquisition_changes"]["trigger_time_ms"]["delta"], -1000)

    def test_reports_bad_inputs_instead_of_a_match(self):
        signals = {4: [0, 1] * 12}
        fixture(self.a, signals)
        for kwargs in ({"mode": 1}, {"mirror": {4: "Disagrees"}}, {"splits": (1,), "omit": "L-4/1"}, {"declared": 7}):
            fixture(self.b, signals, **kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                tool.compare_files(self.a, self.b)
        signals[9] = [0] * 24
        fixture(self.b, signals)
        with ZipFile(self.b) as z:
            entry = z.getinfo("L-9/0")
            data_offset = entry.header_offset + 30 + len(entry.filename)
        raw = bytearray(self.b.read_bytes())
        raw[data_offset] ^= 1
        self.b.write_bytes(raw)
        with self.assertRaises(BadZipFile):
            tool.compare_files(self.a, self.b)

if __name__ == "__main__":
    unittest.main()
