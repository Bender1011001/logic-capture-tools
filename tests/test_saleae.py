"""Check the Saleae transition comparison against small, independently enumerated sample words."""

from itertools import groupby
import json
from pathlib import Path
import random
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "instrument_transfer"))
from recording_compare import compare_files


def fixture(path, channels, *, rate=10_000_000, epoch=1000, first=0, names=None, split=7, version=4, damage=None):
    names = names or {}
    members, manifest, rows = {}, [], []
    for pin, bits in channels.items():
        member = f"digital-{pin}.bin"
        manifest.append({"type":"Digital", "deviceChannel":pin, "file":"./" + member})
        rows.append({"type":"channel", "name":names.get(pin, str(pin)),
                     "channel":{"category":"legacy", "type":"Digital", "deviceChannel":pin}})
        chunks = bytearray()
        for offset in range(0, len(bits), split):
            segment = bits[offset:offset+split]
            payload = bytes(sum(1 for _ in g)-1 for _,g in groupby(segment))
            lo = offset + first
            if version == 1:
                chunks.extend(struct.pack("<6Q", lo, lo+len(segment), len(segment), rate, 1, len(payload)) + payload)
                chunks.extend(struct.pack("<QQQI", 1, 0, 0, segment[0]))
            else:
                chunks.extend(struct.pack("<QQBBQ", lo, lo+len(segment), segment[0], 0, len(payload)) + payload)
        header = struct.pack("<8sIIBdqdBBQ", b"<SALEAE>", version, 100, 1, rate, epoch, 0, 0, 0,
                             (len(bits)+split-1)//split)
        members[member] = header + chunks
    meta = {"version":22, "binData":manifest, "data":{"rowsSettings":rows, "digitalTriggerTime":-1,
            "captureStartTime":{"unixTimeMilliseconds":epoch, "fractionalMilliseconds":0},
            "legacySettings":{"sampleRate":{"digital":rate}}, "timeManager":{"t0":{"type":"startOfCapture"}}}}
    members["meta.json"] = json.dumps(meta).encode()
    if damage:
        damage(members)
    with ZipFile(path, "w") as z:
        for key, data in members.items():
            z.writestr(key, data)
    return path


class SaleaeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.a, self.b = (Path(temp.name)/n for n in ("a.sal","b.sal"))

    def test_sparse_output_matches_bits_across_chunks_and_limits(self):
        rng = random.Random(4271)
        for width in (1, 2, 9, 57):
            a = {p:[rng.randrange(2) for _ in range(width)] for p in (2,5)}
            b = {p:[rng.randrange(2) for _ in range(width+3)] for p in (2,5)}
            fixture(self.a, a, split=3, version=1)
            fixture(self.b, b, split=11)
            for limit in (0,1,3,None):
                r = compare_files(self.a,self.b,limit)
                self.assertEqual(r["samples"]["after_only_interval"], [width,width+3])
                self.assertEqual(r["samples"]["changed_instants"], sum(any(a[p][t] != b[p][t] for p in a) for t in range(width)))
                for p in a:
                    runs, start = [], 0
                    for (x,y),g in groupby(zip(a[p],b[p])):
                        stop = start + sum(1 for _ in g)
                        if x != y:
                            runs.append((start,stop,x,y))
                        start = stop
                    lane = r["channels"][str(p)]
                    got = [(s["start"],s["stop"],s["before"],s["after"]) for s in lane["ranges"]]
                    self.assertEqual(got,runs[:limit])
                    self.assertEqual(lane["range_count"],len(runs))
                    left = [(a[p][i]-a[p][i-1]) for i in range(1,width)]
                    right = [(b[p][i]-b[p][i-1]) for i in range(1,width)]
                    edges = [i+1 for i,(x,y) in enumerate(zip(left,right)) if x!=y]
                    self.assertEqual([e["sample"] for e in lane["transitions"]["events"]],edges[:limit])
                    self.assertEqual(lane["transitions"]["affected_indices"],len(edges))

    def test_time_only_and_one_sided_pins(self):
        wave = [0,1,1,0,1]
        fixture(self.a,{0:wave,2:wave},epoch=1000,first=5,names={0:"clock",2:"old"})
        fixture(self.b,{0:wave,3:wave},epoch=1001,first=6,names={0:"clock",3:"new"})
        r = compare_files(self.a,self.b)
        self.assertEqual(r["samples"]["changed_channel_values"],0)
        self.assertEqual((r["samples"]["before_only_pins"],r["samples"]["after_only_pins"]),([2],[3]))
        edges = r["channels"]["0"]["transitions"]
        self.assertEqual(edges["same_index_different_elapsed_time"],0)
        self.assertEqual(edges["same_index_changed_time"]["absolute_utc"],3)
        self.assertEqual(edges["events"][0]["before_acquisition_ns"],"600")
        self.assertEqual(edges["events"][0]["after_acquisition_ns"],"700")
        self.assertEqual(r["time_grids"]["absolute_utc"]["ranges"],[[0,5]])

    def test_unknown_and_inconsistent_member_fails(self):
        fixture(self.a,{0:[0,1]})
        for f in (lambda d: d.update({"digital-1.bin":b""}),
                  lambda d: d.update({"digital-0.bin":d["digital-0.bin"][:-1]}),
                  lambda d: d.update({"digital-0.bin":d["digital-0.bin"][:8] + bytes([7])+d["digital-0.bin"][9:]}),
                  lambda d: d.update({"digital-0.bin":d["digital-0.bin"] + b"x"})):
            fixture(self.b,{0:[0,1]},damage=f)
            with self.assertRaises(ValueError):
                compare_files(self.a,self.b)


if __name__ == "__main__":
    unittest.main()
