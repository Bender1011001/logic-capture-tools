"""Rename the first physical input in a folder of DSView files, preserving each recording's original data."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from zipfile import BadZipFile

from dsl_editor import write
from dsl_recording import DEFAULT


def digest(path):
    with path.open("rb") as f: return file_digest(f,"sha256").hexdigest()


def publish_folder(staged,destination):
    if os.name=="nt":
        os.rename(staged,destination)
        return
    destination.mkdir()
    ownership=destination.stat()
    try:
        os.replace(staged,destination)
    except BaseException:
        if destination.is_dir() and os.path.samestat(ownership,destination.stat()) and not any(destination.iterdir()):
            destination.rmdir()
        raise


def batch(source,label,output):
    source=source.resolve(strict=True);output=output.resolve()
    if not source.is_dir(): raise ValueError("Input must be a directory")
    if output.exists(): raise FileExistsError(output)
    if source==output or source in output.parents or output in source.parents:
        raise ValueError("Choose separate input and output directories")
    files=sorted((p for p in source.rglob("*") if p.is_file() and p.suffix.lower()==".dsl"),key=lambda p:p.as_posix())
    if not files: raise ValueError("No .dsl recordings in the input folder")
    rule=json.loads(DEFAULT.read_text());start=time.monotonic();rows=[]
    with tempfile.TemporaryDirectory(prefix=".dsl-batch-",dir=output.parent) as temp:
        staged=Path(temp)/"ready";staged.mkdir()
        for src in files:
            if source not in src.resolve(strict=True).parents: raise ValueError("Input path resolves outside the selected folder")
            rel=src.relative_to(source); before=digest(src); item={"path":rel.as_posix(),"source_sha256":before,"source_bytes":src.stat().st_size}
            dst=staged/rel;dst.parent.mkdir(parents=True,exist_ok=True)
            try:
                saved=write(src,dst,label,rule);checked=saved["file_check"];field=saved["operation"]
                if not checked["passed"]: raise RuntimeError("Unverified batch output")
                item.update(status="passed",output_sha256=saved["output_sha256"],output_bytes=dst.stat().st_size,
                            physical_ids=checked["source"]["physical_ids"],old_names=checked["source"]["names"],
                            new_names=checked["actual"]["names"],stored_bits_per_channel=checked["stored_bit_capacity_per_channel"],
                            declared_sample_limit=checked["declared_sample_limit"],waveform_members=checked["waveform_members_checked"],
                            following_name_shift=field["following_decoded_offset_after"]-field["following_decoded_offset_before"])
            except (KeyError,ValueError,BadZipFile) as exc:
                if dst.exists(): raise RuntimeError("Declined input produced an output")
                item.update(status="declined",reason=str(exc))
            if before!=digest(src): raise ValueError("Source changed during batch: "+rel.as_posix())
            rows.append(item)
        report={"label":label,"input_count":len(rows),"passed":sum(r["status"]=="passed" for r in rows),
                "source_bytes":sum(r["source_bytes"] for r in rows),"file_edit_seconds":time.monotonic()-start,"files":rows}
        with (staged/"recording-edit-report.json").open("x",encoding="utf8") as f:
            json.dump(report,f,indent=2);f.write("\n")
        publish_folder(staged,output)
    return report


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source_directory",type=Path);p.add_argument("new_name");p.add_argument("new_output_directory",type=Path)
    a=p.parse_args()
    try:
        r=batch(a.source_directory,a.new_name,a.new_output_directory)
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
        p.exit(1,str(exc)+"\n")
    print(json.dumps({k:v for k,v in r.items() if k!="files"},indent=2))
    raise SystemExit(0 if r["passed"]==r["input_count"] else 2)
