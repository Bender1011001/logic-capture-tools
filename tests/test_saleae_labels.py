"""Exercise each released label kit after extraction into a temporary directory."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
KITS = ROOT / "labels"


def run_cli(work, *arguments, expected_exit=0):
    result = subprocess.run(
        [sys.executable, "-B", *arguments], cwd=work, text=True, capture_output=True
    )
    if result.returncode != expected_exit:
        raise AssertionError((result.returncode, result.stdout, result.stderr))
    return json.loads(result.stdout)


def synthetic_legacy_records(name):
    """Two label records and a payload for checking exactly which bytes move."""
    header = b"\0" * 5 + b"Data save2" + bytes.fromhex("0001010001") + b"\0" * 7
    trailer = bytes.fromhex("000008000000000000f03f000001")
    first = b"\x01" + bytes([len(name)]) + name + trailer
    second = b"\x01\x04Data" + trailer
    return header + first + second + bytes(range(256))


class SaleaeLabelKitTests(unittest.TestCase):
    def test_logic2_renames_d3_and_preserves_the_digital_capture(self):
        with TemporaryDirectory() as temp:
            work = Path(temp)
            with ZipFile(KITS / "recording-label-tool.zip") as kit:
                kit.extractall(work)
            tool = "archive_example/recording_edit.py"
            recipe = "recipes/first-recorded-digital.json"
            source = work / "demo/small_spi.sal"
            original = source.read_bytes()
            self.assertEqual(run_cli(work, tool, "inspect", recipe, source)["old"], "Channel 3")
            receipt = run_cli(work, tool, "rename", recipe, source, "--new", "SPI clock",
                              "--output", "edited", "--backend", "python")
            output = work / "edited" / source.name
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(receipt["output_sha256"], sha256(output.read_bytes()).hexdigest())
            self.assertEqual(receipt["changed_members"], ["meta.json"])
            report = run_cli(work, ROOT / "recording-compare.pyz", source, output, "--json",
                             expected_exit=1)
            self.assertEqual(report["name_changes"], [{"pin": 3, "before": "Channel 3", "after": "SPI clock"}])
            self.assertEqual(report["acquisition_changes"], {})
            self.assertEqual(report["samples"]["shared_pins"], [3, 4, 5])
            self.assertEqual(report["samples"]["compared_per_shared_channel"], 231675)
            self.assertEqual(report["samples"]["changed_instants"], 0)

    def test_logic1_previews_and_rewrites_only_the_first_label(self):
        with TemporaryDirectory() as temp:
            work = Path(temp)
            with ZipFile(KITS / "legacy-logic-label.zip") as kit:
                kit.extractall(work)
            source = work / "input.logicdata"
            output = work / "edited.logicdata"
            original = synthetic_legacy_records(b"Clock")
            source.write_bytes(original)
            header = work / "original.csv"
            header.write_text("Sample, Clock, Data\n", encoding="utf8")
            preview = run_cli(work, "portable.py", "preview", source, "Bus clock")
            self.assertEqual((preview["old"], preview["second"]), ("Clock", "Data"))
            receipt = run_cli(work, "portable.py", "edit", source, "Bus clock", output,
                              "--native-header", header)
            expected = synthetic_legacy_records(b"Bus clock")
            self.assertEqual(output.read_bytes(), expected)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(receipt["output_sha256"], sha256(expected).hexdigest())
            self.assertEqual(receipt["source_sha256"], sha256(original).hexdigest())
