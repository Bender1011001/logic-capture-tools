"""Edit DSView names and restore original timing, including stored capture excerpts."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zipfile import BadZipFile, ZipFile

from ds_fields import edit, fields, replacements, small, tokens, write_members
from dsl_recording import DEFAULT, metadata


def array_span(raw,key):
    """Identify one complete top-level array token without serializing its neighbors."""
    bom=b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    text=raw[len(bom):].decode("utf8")
    dec=json.JSONDecoder()
    def space(i):
        while i<len(text) and text[i] in " \t\n\r":
            i+=1
        return i
    i=space(0)
    if not text.startswith("{",i):
        raise ValueError("Native session metadata must be a JSON object")
    i=space(i+1); hits=[]
    while i<len(text) and text[i]!="}":
        field,i=dec.raw_decode(text,i); i=space(i)
        if not isinstance(field,str) or not text.startswith(":",i):
            raise ValueError("Malformed native session field")
        start=space(i+1); value,end=dec.raw_decode(text,start)
        if field==key:
            if not isinstance(value,list):
                raise ValueError("Expected an array for native decoder settings")
            hits.append((start,end))
        i=space(end)
        if text.startswith("}",i): break
        if not text.startswith(",",i): raise ValueError("Malformed native session object")
        i=space(i+1)
    if len(hits)!=1:
        raise ValueError("Native session must contain one decoder settings array")
    return bom,text,*hits[0]


def decoder_settings(archive,rule):
    session=small(archive,rule["json_member"])
    config=json.loads(session).get("decoder")
    if "decoders" not in archive.namelist():
        if config not in (None,[]):
            raise ValueError("Source has only one copy of nonempty decoder settings")
        return [],None,session
    raw=small(archive,"decoders")
    separate=json.loads(raw)
    if not isinstance(separate,list) or separate!=config:
        raise ValueError("The recording's two decoder settings disagree")
    return config,raw,session


def decoder_updates(source,draft,rule):
    a,original,donor=decoder_settings(source,rule)
    b,current,session=decoder_settings(draft,rule)
    if a==b:
        return {}
    if original is None or current is None:
        raise ValueError("Cannot restore a missing decoder member")
    _,left,start,end=array_span(donor,"decoder")
    bom,right,i,j=array_span(session,"decoder")
    updated=bom+(right[:i]+left[start:end]+right[j:]).encode("utf8")
    if json.loads(updated)!={**json.loads(session),"decoder":a}:
        raise ValueError("Decoder restoration changed additional native metadata")
    return {"decoders":original,rule["json_member"]:updated}


def storage(path,rule,info):
    prefix=rule["numbered_payload_prefix"]
    blocks=info["blocks"]
    members={}
    with ZipFile(path) as z:
        seen=set()
        for entry in z.infolist():
            match=re.fullmatch(re.escape(prefix)+r"(\d+)/(\d+)",entry.filename)
            if not match:
                continue
            pair=tuple(map(int,match.groups()))
            if entry.filename!=f"{prefix}{pair[0]}/{pair[1]}" or pair in seen:
                raise ValueError("Duplicate or ambiguous waveform block")
            seen.add(pair)
            with z.open(entry) as inp:
                members[pair]=(entry.file_size,file_digest(inp,"sha256").hexdigest())
    physical=info["physical_ids"]
    if not (blocks>0 and len(members)==blocks*len(physical)) or any(
            pin not in physical or not 0<=index<blocks for pin,index in members):
        raise ValueError("Waveform blocks disagree with the declared channels or block count")
    lengths={sum(members[pin,i][0] for i in range(blocks)) for pin in physical}
    if len(lengths)!=1 or not min(lengths):
        raise ValueError("Stored digital channels have different or empty extents")
    return members,lengths.pop()*8


def compare(source,recording,label,rule):
    before,after=(metadata(p,rule) for p in (source,recording))
    expected={**before,"names":[label,*before["names"][1:]]}
    same={k:expected[k]==after[k] for k in before}
    with ZipFile(source) as a,ZipFile(recording) as b:
        same["decoder_configuration"]=decoder_settings(a,rule)[0]==decoder_settings(b,rule)[0]
    left,capacity=storage(source,rule,before)
    right,other_capacity=storage(recording,rule,after)
    same["waveform_member_names_lengths_and_bytes"]=left==right
    same["stored_bit_capacity_per_channel"]=capacity==other_capacity
    return {"passed":all(same.values()),"checks":same,"source":before,"actual":after,
            "stored_bit_capacity_per_channel":capacity,"declared_sample_limit":before["samples"],
            "stored_capacity_below_declared_limit":capacity<before["samples"],"waveform_members_checked":len(left)}


def numeric(raw,signed,name):
    if not re.fullmatch(r"-?[0-9]+" if signed else r"[0-9]+",raw):
        raise ValueError("Unsupported integer field "+name)
    n=int(raw)
    minimum=-(1<<63) if signed else 0
    if not minimum<=n<(1<<64):
        raise ValueError("Out-of-range integer field "+name)
    return n


def restore_fields(source,draft,dest,label,rule):
    first=compare(source,draft,label,rule)
    different={k for k,v in first["checks"].items() if not v}
    allowed=set(rule["native_time_fields"])|{"decoder_configuration"}
    if "samples" in different:
        bits=first["stored_bit_capacity_per_channel"]
        if not (first["source"]["samples"]>bits and first["actual"]["samples"]==bits):
            raise ValueError("Native sample limit change does not match the stored excerpt")
        allowed.add("samples")
    if different-allowed:
        raise ValueError("Native recording differs from the source on "+", ".join(sorted(different-allowed)))
    member=rule["text_member"]
    with ZipFile(source) as a, ZipFile(draft) as b:
        old=fields(small(a,member))
        raw=small(b,member)
        current=fields(raw)
        updates=decoder_updates(a,b,rule)
    changes={}; details={}
    keys={k:tuple(v) for k,v in rule["native_time_fields"].items()}
    if "samples" in different:
        keys["samples"]=(rule["section"],"total samples")
    for prop,key in keys.items():
        prior,now=old[key][0],current[key][0]
        signed=prop=="native_trigger_time"
        numeric(prior,signed,prop); numeric(now,signed,prop)
        if prior!=now:
            changes[key]=prior
            details[prop]={"original_literal":prior,"native_save_literal":now}
    # The untouched original spelling is important for signed times and native sentinel values.
    if changes or not updates:
        updates[member]=tokens(raw,current,changes)
    record=write_members(draft,dest,updates)
    return {"restored_fields":details,"restored_decoder_configuration":"decoders" in updates,
            "native_draft_check":first,"archive":record}


def write(source,output,label,rule,draft=None):
    if output.exists():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        new=Path(temp)/"edited.dsl"
        operation=edit(source,new,rule,label) if draft is None else restore_fields(source,draft,new,label,rule)
        result=compare(source,new,label,rule)
        if not result["passed"]:
            raise ValueError("New recording differs on "+", ".join(k for k,v in result["checks"].items() if not v))
        with new.open("rb") as inp:
            identity=file_digest(inp,"sha256").hexdigest()
        os.link(new,output)
    return {"operation":operation,"file_check":result,"output_sha256":identity}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--recipe",type=Path,default=DEFAULT)
    cmds=p.add_subparsers(dest="action",required=True)
    for action in ("inspect","rename","check","restore-timing"):
        cmd=cmds.add_parser(action)
        cmd.add_argument("original",type=Path)
        if action in ("check","restore-timing"): cmd.add_argument("recording",type=Path)
        cmd.add_argument("new_name")
        if action in ("rename","restore-timing"): cmd.add_argument("new_output",type=Path)
    a=p.parse_args()
    try:
        rule=json.loads(a.recipe.read_text())
        if a.action=="inspect": r=replacements(a.original,rule,a.new_name)[1]
        elif a.action=="check": r=compare(a.original,a.recording,a.new_name,rule)
        else: r=write(a.original,a.new_output,a.new_name,rule,getattr(a,"recording",None))
    except (OSError,ValueError,KeyError,BadZipFile,subprocess.SubprocessError) as exc:
        p.exit(2,str(exc)+"\n")
    print(json.dumps(r,indent=2))
    raise SystemExit(0 if r.get("passed",True) else 2)
