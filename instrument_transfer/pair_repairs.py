"""Find the original of each renamed DSView save by waveform, then publish an agreed metadata repair."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile
import time
from zipfile import BadZipFile, ZipFile

from dsl_batch import digest,publish_folder
from dsl_editor import storage,write
from dsl_recording import DEFAULT,metadata


def profile(path,rule):
    m=metadata(path,rule)
    blocks,_=storage(path,rule,m)
    # A resave may replace the trigger fields and the acquisition limit.
    # The original first name has been intentionally replaced in the draft.
    data=[m["mode"],m["rate_hz"],m["physical_ids"],m["names"][1:],
          [[p,b,n,h] for (p,b),(n,h) in sorted(blocks.items())]]
    return sha256(json.dumps(data,separators=(",",":"),ensure_ascii=False).encode()).hexdigest(),m


def repaired_metadata(path,rule):
    with ZipFile(path) as z:
        members=[rule["text_member"],rule["json_member"]]
        if "decoders" in z.namelist():members.append("decoders")
        return tuple((name,sha256(z.read(name)).hexdigest()) for name in members)


def files(root):
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.lower()==".dsl":
            if root not in path.resolve(strict=True).parents:raise ValueError("Input resolves outside its selected folder")
            yield path.relative_to(root).as_posix(),path


def pair(originals,drafts,label,destination,supplied=None):
    originals=originals.resolve(strict=True);drafts=drafts.resolve(strict=True);destination=destination.resolve()
    if not originals.is_dir() or not drafts.is_dir():raise ValueError("Choose two recording directories")
    if destination.exists():raise FileExistsError(destination)
    if any(a==b or a in b.parents or b in a.parents for a,b in (
        (originals,drafts),(originals,destination),(drafts,destination))):
        raise ValueError("Use separate original, saved and output directory trees")
    rule=json.loads(DEFAULT.read_text());start=time.monotonic();index=defaultdict(list);unsupported=[]
    for name,path in files(originals):
        try:
            key,_=profile(path,rule);index[key].append((name,path,digest(path)))
        except (ValueError,KeyError,BadZipFile) as exc:
            unsupported.append({"path":name,"reason":str(exc)})
    index_seconds=time.monotonic()-start
    batch=list(files(drafts))
    if not batch or (not index and not unsupported): raise ValueError("No recordings in one of the input folders")
    supplied={} if supplied is None else supplied
    if not isinstance(supplied,dict) or not all(isinstance(k,str) and isinstance(v,str) for k,v in supplied.items()):
        raise ValueError("Supply a JSON mapping of relative draft filenames to relative original filenames")
    if set(supplied)-{n for n,_ in batch}:raise ValueError("Pairing list names a draft outside this batch")
    results=[]
    with tempfile.TemporaryDirectory(dir=destination.parent,prefix=".ds-pair-") as t:
        root=Path(t);ready=root/"output";ready.mkdir()
        for draft_name,draft in batch:
            draft_sha=digest(draft)
            row={"draft":draft_name,"draft_sha256":draft_sha}
            try:
                key,m=profile(draft,rule)
                if m["names"][0]!=label:raise ValueError("The draft's first physical name differs from the requested label")
                found=index.get(key,[])
                row.update(waveform_key=key,matching_originals=[n for n,_,_ in found])
                if draft_name in supplied:
                    found=[p for p in found if p[0]==supplied[draft_name]]
                    row["supplied_original"]=supplied[draft_name]
                    if not found:raise ValueError("Supplied original does not have the matching waveform and channel mapping")
                candidates={}; by_metadata={}; omitted=[]
                with tempfile.TemporaryDirectory(dir=root) as variants:
                    for name,path,identity in found:
                        if identity not in candidates:
                            out=Path(variants)/(identity+".dsl")
                            try:
                                result=write(path,out,label,rule,draft)
                            except (ValueError,KeyError) as exc:
                                omitted.append({"path":name,"reason":str(exc)})
                                continue
                            candidates[identity]=(repaired_metadata(out,rule),out,result)
                        signature,out,result=candidates[identity]
                        if digest(path)!=identity:raise ValueError("Original changed while pairing")
                        by_metadata.setdefault(signature,[]).append((name,out,result))
                    row["distinct_verified_repairs"]=len(by_metadata)
                    if omitted:row["incompatible"]=omitted
                    if not by_metadata:row["status"]="unmatched"
                    elif len(by_metadata)>1:row["status"]="ambiguous"
                    else:
                        matches=next(iter(by_metadata.values()))
                        name,out,result=matches[0]
                        dst=ready/draft_name;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(out,dst)
                        if digest(dst)!=result["output_sha256"]:raise RuntimeError("Repaired output changed during publication")
                        row.update(status="verified",original=name,equivalent_originals=[n for n,_,_ in matches],
                                   output_sha256=result["output_sha256"],restored_fields=result["operation"]["restored_fields"],
                                   restored_decoder_configuration=result["operation"]["restored_decoder_configuration"])
            except (KeyError,ValueError,BadZipFile) as exc:
                row.update(status="declined",reason=str(exc))
            if digest(draft)!=draft_sha:raise ValueError("Native draft changed during repair")
            results.append(row)
        report={"source_count":sum(len(v) for v in index.values())+len(unsupported),"supported_source_count":sum(len(v) for v in index.values()),
                "distinct_waveform_keys":len(index),"unsupported_sources":unsupported,"draft_count":len(batch),
                "verified":sum(r["status"]=="verified" for r in results),"index_seconds":index_seconds,
                "seconds":time.monotonic()-start,"files":results}
        (ready/"repair-report.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")
        publish_folder(ready,destination)
    return report


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("originals",type=Path);p.add_argument("native_saves",type=Path);p.add_argument("new_name")
    p.add_argument("new_output",type=Path);p.add_argument("--pairings",type=Path)
    a=p.parse_args()
    try:
        r=pair(a.originals,a.native_saves,a.new_name,a.new_output,json.loads(a.pairings.read_text()) if a.pairings else None)
    except (OSError,ValueError) as e:p.exit(1,str(e)+"\n")
    print(json.dumps({k:v for k,v in r.items() if k not in ("files","unsupported_sources")},indent=2))
    raise SystemExit(0 if r["verified"]==r["draft_count"] else 2)
