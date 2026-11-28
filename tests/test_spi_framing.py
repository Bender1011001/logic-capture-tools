"""Check selection discovery, clock phase evidence and incomplete words across recordings."""
from array import array
from bisect import bisect_right
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from test_compare import fixture as dsview_file
from test_saleae import fixture as saleae_file

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "instrument_transfer"))
from spi_framing import fit_framing, predict_frames
from spi_inference import Lane, MODEL_SCHEMA, Rule


def lane(initial, *edges):
    return Lane(initial, array("Q", edges))


def levels(lanes, count):
    return {p: [wire.initial ^ (bisect_right(wire.edges, i) % 2) for i in range(count)] for p, wire in lanes.items()}


def teaching(idle=1, active=1):
    return {4: lane(1 - active, 2, 26, 34, 46),
            7: lane(idle, 5, 7, 9, 11, 18, 20, 22, 24, 38, 40, 42, 44),
            2: lane(0, 8, 16, 21, 41)}


def word_model(data=2):
    return {"schema": MODEL_SCHEMA, "training_words": 3,
            "candidates": [asdict(Rule(7, data, edge, 2, "msb", False)) for edge in ("rising", "falling")]}


class FramingTests(unittest.TestCase):
    def test_discovers_both_polarities_and_keeps_indistinguishable_phases(self):
        for idle in (0, 1):
            for active in (0, 1):
                with self.subTest(idle=idle, active=active):
                    lanes = teaching(idle, active)
                    result = fit_framing(word_model(), lanes, 50)
                    self.assertEqual(len(result["candidates"]), 2)
                    self.assertEqual({(r["select_pin"], r["active_level"], r["clock_idle"])
                                      for r in result["candidates"]}, {(4, active, idle)})
                    self.assertEqual(predict_frames(result, lanes, 50)["status"], "predicted")
                    # Deassert after the last leading edge and before its trailing edge.
                    lanes[4] = lane(1 - active, 2, 23, 34, 46)
                    uncertain = predict_frames(result, lanes, 50)
                    self.assertEqual(uncertain["status"], "ambiguous")
                    self.assertEqual(uncertain["messages"][1]["words"][0]["value"], 2)
                    for expected in (1, 2):
                        refined = fit_framing(result, lanes, 50, [(2, 23, expected)])
                        self.assertEqual(len(refined["candidates"]), 1)
                        edge = "falling" if idle else "rising"
                        if expected == 1:
                            edge = "rising" if idle else "falling"
                        self.assertEqual(refined["candidates"][0]["word"]["clock_edge"], edge)
                        first = predict_frames(refined, lanes, 50)["messages"][0]
                        self.assertEqual(len(first["words"]), expected)
                        self.assertEqual(first["words"][-1]["stop_sample"], 23 if expected == 2 else 12)

    def test_zipapp_recovers_words_in_separate_messages_across_formats(self):
        target = {4: lane(1, 3, 10, 21, 30, 34, 40, 55, 60, 65, 70, 75, 80),
                  7: lane(1, 1, 2, 5, 6, 13, 15, 18, 21, 31, 36, 39, 40, 44, 46, 49, 51, 68, 76, 82, 84),
                  2: lane(0, 12, 17, 48)}
        with TemporaryDirectory() as directory:
            work = Path(directory)
            teach = dsview_file(work / "teach.dsl", levels(teaching(), 50))
            changed = teaching()
            changed[4] = lane(0, 2, 23, 34, 46)
            probe = saleae_file(work / "probe.sal", levels(changed, 50))
            unseen = saleae_file(work / "unseen.sal", levels(target, 92))
            model = work / "model.json"
            model.write_text(json.dumps(word_model()))

            def cli(*args):
                raw = subprocess.check_output([sys.executable, "-B", str(ROOT / "recording-compare.pyz"),
                                               "--spi", *map(str, args)])
                return json.loads(raw)

            initial = cli("fit-framing", model, teach)
            model.write_text(json.dumps(initial))
            model.write_text(json.dumps(cli("fit-framing", model, probe, "--message", 2, 23, 2)))
            answer = cli("predict", model, unseen)
            self.assertEqual(answer["status"], "predicted")
            self.assertEqual(answer["interval_status_counts"],
                             {"clipped": 2, "decoded": 2, "partial": 1, "empty": 1, "clock_mismatch": 1})
            self.assertEqual([(m["start_sample"], m["stop_sample"]) for m in answer["messages"]],
                             [(None, 3), (10, 21), (30, 34), (40, 55), (60, 65), (70, 75), (80, None)])
            words = [w for m in answer["messages"] for w in m["words"]]
            self.assertEqual(words, [{"start_sample": 13, "stop_sample": 19, "value": 2},
                                     {"start_sample": 44, "stop_sample": 52, "value": 1}])
            cropped = cli("predict", model, unseen, "--start", 12, "--stop", 55)
            self.assertEqual(cropped["word_count"], 1)
            self.assertIsNone(cropped["messages"][0]["start_sample"])

    def test_conflicting_selects_or_values_stay_ambiguous(self):
        lanes = teaching()
        lanes[8] = lanes[4]
        model = fit_framing(word_model(), lanes, 50)
        self.assertEqual({r["select_pin"] for r in model["candidates"]}, {4, 8})
        lanes[8] = lane(0, 3, 26, 34, 46)
        report = predict_frames(model, lanes, 50)
        self.assertEqual(report["status"], "ambiguous")
        self.assertNotIn("messages", report)
        del lanes[8]
        with self.assertRaisesRegex(ValueError, "missing"):
            predict_frames(model, lanes, 50)
        lanes[9] = lane(0)
        words = word_model()
        words["candidates"].extend(word_model(9)["candidates"])
        report = predict_frames(fit_framing(words, lanes, 50), lanes, 50)
        self.assertEqual(report["ambiguous_words"], 3)
        self.assertTrue(all(w["value"] is None for m in report["messages"] for w in m["words"]))

    def test_dirty_calibration_needs_an_observed_message(self):
        lanes = teaching()
        lanes[7] = lane(1, 5, 7, 9, 11, 18, 20, 22, 24, 28, 29, 38, 40, 42, 44)
        with self.assertRaisesRegex(ValueError, "No SPI framing rule"):
            fit_framing(word_model(), lanes, 50)
        model = fit_framing(word_model(), lanes, 50, [(2, 26, 2)])
        self.assertEqual(predict_frames(model, lanes, 50)["word_count"], 3)
        for observation in ((2, 25, 2), (2, 26, 9), (0, 26, 2), (2, 26, -1)):
            with self.subTest(observation=observation), self.assertRaises(ValueError):
                fit_framing(model, lanes, 50, [observation])
        model["candidates"][0]["select_pin"] = 7
        with self.assertRaisesRegex(ValueError, "Invalid SPI framing"):
            predict_frames(model, lanes, 50)


if __name__ == "__main__":
    unittest.main()
