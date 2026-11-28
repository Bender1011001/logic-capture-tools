"""Check layout recovery and uncertainty against waveforms with known, hidden layouts."""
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
from spi_inference import Example, fit, load_rules, predict, read_lanes


def signals(words, width, *, lsb=False, inverted=False, decoy=None):
    # Each physical bit occupies four ticks. Only the rising edge sees the
    # intended level. The falling edge sees the line driven back to zero.
    pins = {9: [], 2: []}
    if decoy is not None:
        pins[5] = []
    for index, value in enumerate(words):
        for offset in range(width):
            position = offset if lsb else width - 1 - offset
            bit = ((value >> position) & 1) ^ inverted
            pins[9].extend((0, 1, 0, 0))
            pins[2].extend((bit, bit, 0, 0))
            if decoy is not None:
                other = ((decoy[index] >> position) & 1) ^ inverted
                pins[5].extend((other, other, 0, 0))
    return pins


class SpiTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def cli(self, expected, *args):
        result = subprocess.run([sys.executable, "-B", str(ROOT/"recording-compare.pyz"),
                                 "--spi", *map(str,args)], capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def test_zipapp_learns_a_layout_and_decodes_another_format(self):
        teach, unseen = (0x9A, 0x2C, 0x01, 0x93), (0xC3, 0x8F, 0xEA, 0x77)
        source = dsview_file(self.work/"a.dsl", signals(teach,8,lsb=True,inverted=True))
        other = saleae_file(self.work/"new.sal", signals(unseen,8,lsb=True,inverted=True),
                            names={2:"arbitrary",9:"another arbitrary label"}, split=11)
        model = self.cli(0, "fit", source, "--example", 0, 128, "9a 2c 01 93")
        self.assertEqual(model["candidates"], [{"clock_pin":9, "data_pin":2, "clock_edge":"rising",
                         "word_bits":8, "bit_order":"lsb", "inverted":True}])
        output = self.work/"model.json"
        output.write_text(json.dumps(model), encoding="utf-16")  # Windows shell redirection
        self.assertEqual(self.cli(0, "predict", output, other)["words"], list(unseen))
        self.assertEqual(self.cli(0, "predict", output, other, "--start",32,"--stop",96)["words"],
                         list(unseen[1:3]))
        self.assertEqual(self.cli(2,"predict",output,other,"--stop",5)["status"],"error")

    def test_retains_ambiguous_data_pins_until_a_new_example_separates_them(self):
        words = (2,9,13,1,10)
        wrong = (2,9,13,8,10)
        a = saleae_file(self.work/"a.sal", signals(words,4,decoy=wrong))
        count, lanes = read_lanes(a)
        prefix = Example(0,48,words[:3])
        model = fit(lanes,count,[prefix])
        self.assertEqual({rule.data_pin for rule in load_rules(model)}, {2,5})
        report = predict(model,lanes,count)
        self.assertEqual(report["status"],"ambiguous")
        self.assertEqual(report["words"],[2,9,13,None,10])
        refined = fit(lanes,count,[prefix,Example(48,64,(1,))])
        self.assertEqual(predict(refined,lanes,count)["words"], list(words))
        model_path = self.work/"model.json"
        model_path.write_text(json.dumps(model))
        self.assertEqual(self.cli(2,"predict",model_path,a)["ambiguous_words"],1)
        query = self.cli(0, "probe", model_path, a)
        self.assertEqual(query["word_index"], 3)
        self.assertEqual(query["alternatives"], [{"value":1,"rules":1},{"value":8,"rules":1}])
        self.assertEqual(query["worst_case_remaining"], 1)
        updated = self.cli(0,"refine",model_path,a,3,"01")
        self.assertEqual(updated,refined)
        self.assertEqual(self.cli(2,"refine",model_path,a,3,"ff")["status"],"error")
        model_path.write_text(json.dumps(updated))
        self.assertEqual(self.cli(0,"probe",model_path,a)["status"],"no_disagreement")

    def test_fit_ignores_later_samples_and_reads_wide_words(self):
        prefix = (0xA80,0x40F,0x028)
        span = len(prefix) * 12 * 4
        models = []
        for i, tail in enumerate(((0,0),(0x987,0xFFF))):
            path = dsview_file(self.work/f"capture{i}.dsl", signals(prefix+tail,12))
            count, lanes = read_lanes(path)
            model = fit(lanes,count,[Example(0,span,prefix)])
            self.assertEqual(predict(model,lanes,count,span)["words"], list(tail))
            models.append(model)
        self.assertEqual(*models)

    def test_invalid_evidence_and_incompatible_captures(self):
        words = (3,1,9,13)
        count, lanes = read_lanes(dsview_file(self.work/"a.dsl",signals(words,4)))
        for sample in [Example(0,0,(3,)),Example(0,count+1,words),Example(0,count,()),
                       Example(0,count,(0xFFFF,)*4)]:
            with self.subTest(sample=sample), self.assertRaises(ValueError):
                fit(lanes,count,[sample])
        model = fit(lanes,count,[Example(0,count,words)])
        with self.assertRaisesRegex(ValueError,"missing"):
            predict(model,{9:lanes[9]},count)
        for bad in ([], {"schema":"unknown"}, {"schema":model["schema"],"candidates":[]},
                    {**model,"candidates":[{**model["candidates"][0],"word_bits":0}]}):
            with self.subTest(model=bad), self.assertRaises(ValueError):
                load_rules(bad)


if __name__ == "__main__":
    unittest.main()
