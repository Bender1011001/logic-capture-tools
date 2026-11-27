"""Rename a DSView logic channel or restore the capture timing after DSView saves a copy."""

import argparse
from fractions import Fraction
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zipfile import BadZipFile, ZipFile

from ds_fields import edit, locate, replacements, restore
from packed_witness import read_packed


DEFAULT = Path(__file__).resolve().parent/"evidence/revision-rule.json"


def metadata(path, rule):
    with ZipFile(path) as archive:
        _, table, cols, _, _ = locate(archive, rule)
    group = rule["section"]
    rate = re.fullmatch(r"([0-9.]+)\s*([kMGT]?)Hz", table[group,"samplerate"][0])
    if not rate:
        raise ValueError("Unsupported acquisition rate")
    clock = Fraction(rate[1]) * {"":1, "k":1000, "M":10**6, "G":10**9, "T":10**12}[rate[2]]
    if clock <= 0 or clock.denominator != 1:
        raise ValueError("Expected a positive whole number of samples per second")
    return {"physical_ids":[i for i, _, _ in cols], "names":[name for _, _, name in cols],
            "mode": table[group,"device mode"][0], "rate_hz": int(clock),
            "samples": int(table[group,"total samples"][0]), "blocks": int(table[group,"total blocks"][0]),
            **{key:int(table[tuple(field)][0]) for key, field in rule["native_time_fields"].items()}}


def check(source, recording, label, rule):
    source_info = metadata(source, rule)
    actual = metadata(recording, rule)
    expected = {**source_info, "names": [label, *source_info["names"][1:]]}
    state = {key: expected[key] == actual[key] for key in expected}
    before, after = (read_packed(p, rule, "lsb") for p in (source, recording))
    for key in before:
        if key != "names":
            state[key] = before[key] == after[key]
    return {"passed":all(state.values()), "checks":state, "source":source_info, "actual":actual,
            "packed_words_sha256":after["all_packed_sample_words_sha256"],
            "edges_sha256":after["transition_ticks_and_words_sha256"], "initial_plus_changes":after["initial_plus_changes"]}


def write_checked(source, label, output, rule, native_save=None):
    if output.exists():
        raise FileExistsError("Output already exists: "+str(output))
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp)/"recording.dsl"
        if native_save is None:
            operation = edit(source,stage,rule,label)
        else:
            before, draft = (metadata(p, rule) for p in (source, native_save))
            for key in ("physical_ids","mode","rate_hz","samples","blocks"):
                if before[key] != draft[key]:
                    raise ValueError("Native save has different acquisition geometry: "+key)
            operation = restore(source,native_save,stage,rule,label)
        result = check(source,stage,label,rule)
        if not result["passed"]:
            raise ValueError("Saved copy differs on "+", ".join(k for k,v in result["checks"].items() if not v))
        with stage.open("rb") as inp:
            identity = file_digest(inp,"sha256").hexdigest()
        os.link(stage,output)
    return {"output_sha256":identity,"operation":operation,"readback":result}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--recipe",type=Path,default=DEFAULT)
    subs = p.add_subparsers(dest="action",required=True)
    for action in ("inspect","rename","check","restore-timing"):
        cmd = subs.add_parser(action)
        cmd.add_argument("original",type=Path)
        if action in ("check","restore-timing"):
            cmd.add_argument("recording",type=Path)
        cmd.add_argument("new_name")
        if action in ("rename","restore-timing"):
            cmd.add_argument("new_output",type=Path)
    a = p.parse_args()
    try:
        rule = json.loads(a.recipe.read_text(encoding="utf8"))
        if a.action == "inspect":
            result = replacements(a.original,rule,a.new_name)[1]
        elif a.action == "check":
            result = check(a.original,a.recording,a.new_name,rule)
        else:
            result = write_checked(a.original,a.new_name,a.new_output,rule,getattr(a,"recording",None))
    except (BadZipFile,ValueError,KeyError,OSError,subprocess.SubprocessError) as exc:
        p.exit(2,str(exc)+"\n")
    print(json.dumps(result,indent=2))
    raise SystemExit(0 if result.get("passed",True) else 2)
