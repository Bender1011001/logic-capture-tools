"""Check the distributed examples against the original applications' outputs."""
import csv
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "recording-compare.pyz"
DS = ROOT / "examples" / "dsview"
LOGIC = ROOT / "examples" / "saleae"
EDITOR = ROOT / "instrument_transfer" / "dsl_editor.py"


def compare_cli(left, right, expected_exit):
    command = [sys.executable, str(APP), str(left), str(right), "--json", "--all"]
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode != expected_exit:
        raise AssertionError((result.returncode, result.stdout, result.stderr))
    return json.loads(result.stdout)


def logic_rows(name):
    with (LOGIC / (name + "-relative.csv")).open(newline="", encoding="utf-8-sig") as stream:
        rows = csv.reader(stream)
        labels = next(rows)[1:]
        states = {}
        for time, *levels in rows:
            tick = Fraction(time) * 50_000_000
            if tick.denominator != 1:
                raise ValueError(f"Export time {time} is off the 50 MHz sample grid")
            states[int(tick)] = tuple(map(int, levels))
    return labels, states


class ExampleTests(unittest.TestCase):
    def test_logic_exports(self):
        left, right = "gyro-native", "gyro-edge"
        report = compare_cli(LOGIC / (left + ".sal"), LOGIC / (right + ".sal"), 1)
        names_a, a = logic_rows(left)
        names_b, b = logic_rows(right)
        self.assertEqual(report["name_changes"], [
            {"pin": pin, "before": old, "after": new}
            for pin, (old, new) in enumerate(zip(names_a, names_b)) if old != new
        ])
        ticks = sorted(a.keys() | b.keys())
        self.assertEqual(ticks[0], 0)
        self.assertEqual(ticks[-1], report["samples"]["compared_per_shared_channel"])
        changed_by_pin = {pin: set() for pin in range(len(names_a))}
        for tick, end in zip(ticks, ticks[1:]):
            if tick in a:
                before = a[tick]
            if tick in b:
                after = b[tick]
            for pin, (x, y) in enumerate(zip(before, after)):
                if x != y:
                    changed_by_pin[pin].update(range(tick, end))
        for pin, expected in changed_by_pin.items():
            ranges = report["channels"][str(pin)]["ranges"]
            self.assertEqual({i for r in ranges for i in range(r["start"], r["stop"])}, expected)
        self.assertEqual(changed_by_pin[0], {16750419, 16750420, 16750421})
        self.assertEqual(changed_by_pin[2], {16750421, 16750422, 16750423})
        self.assertEqual(report["samples"]["changed_instants"], 5)
        self.assertEqual(report["samples"]["changed_channel_values"], 6)

    def test_dsview_saves(self):
        for file, broken in (("stock-save.dsl", True), ("fixed-save.dsl", False)):
            with self.subTest(file=file):
                report = compare_cli(DS / "generated.dsl", DS / file, 1)
                self.assertEqual(report["samples"]["changed_instants"], 0)
                self.assertEqual(report["samples"]["compared_per_shared_channel"], 4096)
                self.assertEqual(report["name_changes"], [{"pin": 0, "before": "Clock", "after": "Clock input"}])
                if broken:
                    changes = report["acquisition_changes"]
                    self.assertEqual(changes["trigger_sample"], {"before": 1234, "after": 0, "delta": -1234})
                    self.assertEqual(changes["trigger_time_ms"]["before"], 1700000000123)
                    self.assertNotEqual(changes["trigger_time_ms"]["after"], 1700000000123)
                else:
                    self.assertEqual(report["acquisition_changes"], {})

    @unittest.skipUnless(shutil.which("7z") or shutil.which("7zz"), "DSView writing requires 7-Zip")
    def test_restore_saved_capture(self):
        original, stock = DS / "generated.dsl", DS / "stock-save.dsl"
        hashes = [sha256(p.read_bytes()).digest() for p in (original, stock)]
        with TemporaryDirectory() as temp:
            output = Path(temp) / "repaired.dsl"
            result = subprocess.run([sys.executable, str(EDITOR), "restore-timing", str(original),
                                     str(stock), "Clock input", str(output)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            compare_cli(output, DS / "fixed-save.dsl", 0)
            self.assertEqual(hashes, [sha256(p.read_bytes()).digest() for p in (original, stock)])

    @unittest.skipUnless(shutil.which("7z") or shutil.which("7zz"), "DSView writing requires 7-Zip")
    def test_batch_rename_and_pair_with_unrelated_filenames(self):
        with TemporaryDirectory() as temp:
            work = Path(temp)
            originals, saves = work / "originals", work / "saves"
            originals.mkdir()
            saves.mkdir()
            shutil.copyfile(DS / "generated.dsl", originals / "session-A.dsl")
            shutil.copyfile(DS / "stock-save.dsl", saves / "unrelated-name.dsl")
            for script, args in (
                ("dsl_batch.py", [originals, "Clock input", work / "renamed"]),
                ("pair_repairs.py", [originals, saves, "Clock input", work / "repaired"]),
            ):
                result = subprocess.run([sys.executable, str(EDITOR.with_name(script)), *map(str, args)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            compare_cli(work / "renamed" / "session-A.dsl", DS / "fixed-save.dsl", 0)
            compare_cli(work / "repaired" / "unrelated-name.dsl", DS / "fixed-save.dsl", 0)


if __name__ == "__main__":
    unittest.main()
