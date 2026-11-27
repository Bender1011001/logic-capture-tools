"""Apply the frozen sigrok I²C wire detector to unlabeled DSView sample streams."""

from datetime import datetime, timezone
from fractions import Fraction
import heapq
from pathlib import Path
import re
import sys
from zipfile import ZipFile

from packed_witness import edges

ROOT=Path(__file__).resolve().parent
ROLES=ROOT.parent/"i2c_roles"
sys.path.insert(0,str(ROLES))
from boundaries import identify_with_boundaries
from identify import Trace


def anonymous(path):
    with ZipFile(path) as archive:
        head=archive.read("header")
        def value(key):
            hits=re.findall(rb"(?m)^"+key+rb"[ \t]*=[ \t]*([^\r\n]+)",head)
            if len(hits)!=1:
                raise ValueError("Ambiguous numerical recording geometry")
            return hits[0]
        count=int(value(b"total samples"))
        blocks=int(value(b"total blocks"))
        r=re.fullmatch(rb"([\d.]+)\s*([kMGT]?)Hz",value(b"samplerate"))
        if not r:
            raise ValueError("Unsupported sample rate")
        clock=Fraction(r[1].decode())*{b"":1,b"k":1000,b"M":10**6,b"G":10**9,b"T":10**12}[r[2]]
        physical={}
        for name in archive.namelist():
            m=re.fullmatch(r"L-(\d+)/(\d+)",name)
            if m:
                physical.setdefault(int(m[1]),[]).append((int(m[2]),name))
        if len(physical) not in range(2,17) or any(i>=16 for i in physical):
            raise ValueError("Frozen detector needs two through sixteen physical digital inputs")
        if count<=0 or clock.denominator!=1 or clock<=0 or any(
                [n for n,_ in sorted(items)]!=list(range(blocks)) for items in physical.values()):
            raise ValueError("Unsupported packed recording geometry")
        def stream(pin):
            names=[name for _,name in sorted(physical[pin])]
            for t,bit in edges(archive,names,count,"lsb"):
                yield t,pin,bit
        events=[]; prev=None; word=0
        for tick,pin,bit in heapq.merge(*(stream(i) for i in physical)):
            if tick!=prev and prev is not None:
                events.append((prev,word))
            word=word|(1<<pin) if bit else word & ~(1<<pin)
            prev=tick
        if prev is None:
            raise ValueError("No digital samples")
        events.append((prev,word))
        return Trace(int(clock),sum(1<<i for i in physical),count,tuple(events))


def forecast():
    from native_study import E, acquire, digest, read, seal
    from transfer_panel import PLAN as CROSS, acquire_case
    plan=E/"wire-transfer-plan.json"
    out=E/"wire-transfer-predictions.json"
    hashes={p.name:digest(p) for p in (ROLES/"identify.py",ROLES/"boundaries.py",ROOT/"packed_witness.py")}
    if not plan.exists():
        seal(plan,{"utc":datetime.now(timezone.utc).isoformat(),"hashes":hashes,
                   "source_sets":["h01","h02","h03","h04",*[r["id"] for r in read(CROSS)["cases"]]],
                   "criterion":"Run the unchanged waveform rule from the earlier sigrok I2C study. Supply physical bits, enabled wire numbers, sample indices, sample extent and recording rate. Exclude names, protocols, publisher descriptions and decoder configuration from its input. Seal all output before reading the native recording's configured bus wiring. The four earlier DSView files have known rename readbacks. The five new projects contribute one previously unseen recording each."})
    if read(plan)["hashes"]!=hashes:
        raise ValueError("Frozen detector changed")
    if out.exists():
        return read(out)
    known={k:acquire(k) for k in ("h01","h02","h03","h04")}
    sources={**known,**{r["id"]:acquire_case(r) for r in read(CROSS)["cases"]}}
    predictions=[]
    for key,source in sources.items():
        row={"id":key,"source_sha256":digest(source)}
        try:
            trace=anonymous(source)
            r=identify_with_boundaries(trace)
            row.update(status=r["decision"],pair=r["pair"],decision=r["qualified_pairs"],
                       active={k:v for k,v in r["physical_edge_counts"].items() if v},
                       samples=trace.frames,rate=trace.rate,distinct_states=len(trace.events))
        except (ValueError,KeyError) as exc:
            row.update(status="unsupported",reason=str(exc))
        predictions.append(row)
    result={"plan_sha256":digest(plan),"utc":datetime.now(timezone.utc).isoformat(),"cases":predictions}
    seal(out,result)
    return result


if __name__=="__main__":
    print([(r["id"],r["status"],r.get("pair")) for r in forecast()["cases"]])
