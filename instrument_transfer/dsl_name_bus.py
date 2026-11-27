"""Infer the clock and data inputs of a known I²C recording from their sampled levels."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import tempfile
from zipfile import ZipFile

from ds_fields import json_field, locate, tokens, write_members
from dsl_recording import DEFAULT, metadata
from packed_witness import read_packed
from wire_transfer import anonymous, identify_with_boundaries


NAMES=("I2C clock (SCL)","I2C data (SDA)")


def predict(source):
    trace=anonymous(source)
    result=identify_with_boundaries(trace)
    return {"status":result["decision"],"pair":result["pair"],"qualifying_pairs":result["qualified_pairs"],
            "sample_count":trace.frames,"sample_rate":trace.rate}


def name_known_i2c(source,new_output,rule):
    if new_output.exists():
        raise FileExistsError(new_output)
    outcome=predict(source)
    if outcome["pair"] is None:
        raise ValueError(outcome["status"])
    mapping=dict(zip(outcome["pair"],NAMES))
    with ZipFile(source) as archive:
        raw,table,cols,mirror,row_ids=locate(archive,rule)
    expected=[]; changes={}
    for (pin,key,old),row in zip(cols,row_ids):
        new=mapping.get(pin,old)
        expected.append(new)
        if new!=old:
            changes[rule["section"],key]=new
            mirror=json_field.replace(mirror,[[rule["array"],row,rule["name_property"]]],old,new)
    if not changes:
        raise ValueError("Both role labels already have the requested names")
    if any(expected.count(title)!=1 for title in NAMES):
        raise ValueError("A role name collides with another stored channel")
    updates={rule["text_member"]:tokens(raw,table,changes),rule["json_member"]:mirror}
    with tempfile.TemporaryDirectory(dir=new_output.parent) as tmp:
        edited=Path(tmp)/"named.dsl"
        evidence=write_members(source,edited,updates)
        baseline,actual=(metadata(p,rule) for p in (source,edited))
        expected_meta={**baseline,"names":expected}
        checks={k:v==actual[k] for k,v in expected_meta.items()}
        before,after=(read_packed(p,rule,"lsb") for p in (source,edited))
        checks.update({k:v==after[k] for k,v in {**before,"names":expected}.items()})
        if not all(checks.values()):
            raise ValueError("Named file failed its samples, timing or all-name comparison")
        before_after={"checks":checks,"passed":True,"source":baseline,"actual":actual,
                      "packed_words_sha256":after["all_packed_sample_words_sha256"]}
        with edited.open("rb") as inp:
            identity=file_digest(inp,"sha256").hexdigest()
        os.link(edited,new_output)
    return {"inference":outcome,"expected_names":expected,"archive":evidence,
            "file_checks":before_after,"output_sha256":identity}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_subparsers(dest="action",required=True)
    read=mode.add_parser("identify"); read.add_argument("recording",type=Path)
    write=mode.add_parser("name-i2c"); write.add_argument("recording",type=Path); write.add_argument("output",type=Path)
    a=p.parse_args()
    try:
        r=predict(a.recording) if a.action=="identify" else name_known_i2c(a.recording,a.output,json.loads(DEFAULT.read_text()))
    except (OSError,KeyError,ValueError) as exc:
        p.exit(2,str(exc)+"\n")
    print(json.dumps(r,indent=2))
    raise SystemExit(2 if r.get("status") is not None and r.get("pair") is None else 0)
