"""Learn paired text/JSON channel names and restore calibrated acquisition-time fields in DSView copies."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

BASE=Path(__file__).resolve().parent
sys.path.insert(0,str(BASE.parent/"archive_example"))
import fast_archive
import json_field


def fields(raw):
    values={}
    group=None
    offset=0
    for line in raw.splitlines(keepends=True):
        body=line.rstrip(b"\r\n")
        heading=re.fullmatch(rb"\[([^]\r\n]+)\][ \t]*",body)
        pair=re.fullmatch(rb"([^;#=\r\n]+?)[ \t]*=[ \t]*(.*)",body) if group is not None else None
        if heading:
            group=heading[1].decode("utf8")
        elif pair:
            key=(group,pair[1].decode("utf8").strip())
            if key in values:
                raise ValueError("Repeated text metadata field "+repr(key))
            values[key]=(pair[2].decode("utf8"),offset+pair.start(2),offset+pair.end(2))
        offset+=len(line)
    return values


def tokens(raw,entries,replacements):
    for key,new in sorted(replacements.items(),key=lambda x:entries[x[0]][1],reverse=True):
        _,a,b=entries[key]
        raw=raw[:a]+new.encode("utf8")+raw[b:]
    return raw


def small(z,name):
    if z.getinfo(name).file_size>4*1024**2:
        raise ValueError("Metadata exceeds the calibrated size limit")
    return z.read(name)


def labels(table,group,prefix):
    tagged=[]
    for (section,key),entry in table.items():
        suffix=key.removeprefix(prefix)
        if section==group and key.startswith(prefix) and suffix.isascii() and suffix.isdigit():
            tagged.append((int(suffix),key,entry[0]))
    tagged.sort()
    if len(tagged)<2 or len({n for n,_,_ in tagged})!=len(tagged):
        raise ValueError("At least two uniquely numbered channel names are required")
    return tagged


def learn(original,unchanged,second,renamed,old,new,obs):
    text_matches=[]; json_matches=[]
    with ZipFile(original) as src, ZipFile(unchanged) as a, ZipFile(second) as b, ZipFile(renamed) as c:
        common=set(a.namelist())&set(b.namelist())&set(c.namelist())
        for name in sorted(common):
            if max(z.getinfo(name).file_size for z in (a,b,c))>4*1024**2:
                continue
            x,y,z=(v.read(name) for v in (a,b,c))
            if x==z:
                continue
            try:
                tx,ty,tz=map(fields,(x,y,z))
                for key,value in tx.items():
                    if value[0]==old and ty.get(key,("",))[0]==old and tz.get(key,("",))[0]==new:
                        text_matches.append((name,key,tx))
            except (UnicodeError,ValueError):
                pass
            try:
                n1,n2,n3=(json_field.parse(data).nodes for data in (x,y,z))
                for k,v in n1.items():
                    if v==("str",old) and n2.get(k)==v and n3.get(k)==("str",new):
                        json_matches.append((name,k,json.loads(x)))
            except (UnicodeError,ValueError):
                pass
        if len(text_matches)!=1 or len(json_matches)!=1:
            raise ValueError("Training must isolate one text field and one JSON name mirror")
        text,key,tx=text_matches[0]
        match=re.fullmatch(r"(.*?)([0-9]+)",key[1])
        if not match:
            raise ValueError("The demonstrated text key is not numbered")
        prefix=match[1]; group=key[0]
        columns=labels(tx,group,prefix)
        json_name,path,document=json_matches[0]
        if len(path)!=3 or not isinstance(path[1],int) or path[2] not in document[path[0]][path[1]]:
            raise ValueError("The demonstrated JSON mirror is not in a row array")
        array,_,field=path
        ids=[]
        for sibling in document[array][path[1]]:
            matched=[(r.get(sibling),r.get(field)) for r in document[array]]
            if all(sum(type(i) is int and n==i and value==name for i,value in matched)==1 for n,_,name in columns):
                ids.append(sibling)
        if not ids or int(match[2])!=columns[0][0]:
            raise ValueError("Training does not identify the first physical name and its mirror")
        tsource=fields(small(src,text))
        native_times={}
        for prop in ("native_trigger_time","native_trigger_position"):
            prior,after=obs["original"][prop],obs["native_nochange"][prop]
            hits=[k for k,v in tsource.items() if v[0]==str(prior) and k in tx and tx[k][0]==str(after)]
            if prior==after or len(hits)!=1:
                raise ValueError("Native control does not identify a unique changing field for "+prop)
            native_times[prop]=list(hits[0])
        payload_prefixes={m[1] for n in common if (m:=re.fullmatch(r"([^0-9/]+)[0-9]+/[0-9]+",n))}
        if len(payload_prefixes)!=1:
            raise ValueError("Cannot identify one numbered waveform member family")
    return {"text_member":text,"section":group,"probe_prefix":prefix,"json_member":json_name,
            "array":array,"name_property":field,"candidate_index_properties":sorted(ids),
            "native_time_fields":native_times,"numbered_payload_prefix":payload_prefixes.pop()}


def locate(z,rule):
    raw=small(z,rule["text_member"])
    table=fields(raw)
    columns=labels(table,rule["section"],rule["probe_prefix"])
    mirror=small(z,rule["json_member"])
    rows=json.loads(mirror)[rule["array"]]
    options=[]
    for prop in rule["candidate_index_properties"]:
        matches=[]
        for index,_,name in columns:
            ids=[i for i,r in enumerate(rows) if type(r.get(prop)) is int and r[prop]==index
                 and r.get(rule["name_property"])==name]
            if len(ids)!=1:
                break
            matches.append(ids[0])
        if len(matches)==len(columns):
            options.append(tuple(matches))
    if len(set(options))!=1:
        raise ValueError("The numbered channel list has no unique mapping to the JSON name rows")
    return raw,table,columns,mirror,options[0]


def replacements(source,rule,new):
    if not new.isascii() or not new.isprintable() or not 1<=len(new)<=128 or new!=new.strip() or "," in new:
        raise ValueError("Use a printable ASCII label of 1–128 characters without commas or surrounding spaces")
    with ZipFile(source) as z:
        raw,table,cols,mirror,order=locate(z,rule)
    i,key,old=cols[0]
    if new in [name for _,_,name in cols]:
        raise ValueError("The requested label already occurs")
    first=(rule["section"],key)
    second=(rule["section"],cols[1][1])
    text=tokens(raw,table,{first:new})
    path=[rule["array"],order[0],rule["name_property"]]
    updates={rule["text_member"]:text,rule["json_member"]:json_field.replace(mirror,[path],old,new)}
    return updates,{"physical_index":i,"old":old,"new":new,"next_physical_index":cols[1][0],"following":cols[1][2],
        "following_decoded_offset_before":table[second][1],"following_decoded_offset_after":fields(text)[second][1],
        "all_source_names":[n for _,_,n in cols],"json_path":path}


def write_members(source,destination,updates):
    source,destination=source.resolve(),destination.resolve()
    if destination.exists():
        raise FileExistsError(destination)
    exe=shutil.which("7zz") or shutil.which("7z")
    if not exe:
        raise ValueError("The verified member writer requires 7-Zip")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        d=Path(temp); files=d/"members"; files.mkdir()
        candidate=d/"candidate.zip"
        shutil.copyfile(source,candidate)
        for name,body in updates.items():
            target=files.joinpath(*fast_archive.safe_member(name).parts)
            target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(body)
        subprocess.run([exe,"a","-tzip","-y","-bd","-bb0","-spd",str(candidate),"--",*sorted(updates)],
                       cwd=files,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
        certificate=fast_archive.certify(source,candidate,updates)
        os.link(candidate,destination)
    return certificate


def edit(source,destination,rule,new):
    updates,info=replacements(source,rule,new)
    return {**info,"archive":write_members(source,destination,updates)}


def restore(source,native_save,destination,rule,new):
    with ZipFile(source) as a,ZipFile(native_save) as b:
        _,original,cols,_,_=locate(a,rule)
        raw,target,after,_,_=locate(b,rule)
        if [(i,n) for i,_,n in after]!=[(i,new if j==0 else n) for j,(i,_,n) in enumerate(cols)]:
            raise ValueError("Native saved channel identities do not match this edit")
        pattern=re.compile(re.escape(rule["numbered_payload_prefix"])+r"[0-9]+/[0-9]+")
        left={n for n in a.namelist() if pattern.fullmatch(n)}
        right={n for n in b.namelist() if pattern.fullmatch(n)}
        if not left or left!=right:
            raise ValueError("Native save has a different waveform member layout")
        for name in left:
            with a.open(name) as u,b.open(name) as v:
                if file_digest(u,"sha256").digest()!=file_digest(v,"sha256").digest():
                    raise ValueError("Native waveform member differs from source: "+name)
        changes={}
        report={}
        for prop,key in rule["native_time_fields"].items():
            key=tuple(key)
            old=original[key][0]; current=target[key][0]
            if not (old.isascii() and old.isdigit() and current.isascii() and current.isdigit()):
                raise ValueError("Unsupported native timing representation")
            changes[key]=old; report[prop]={"source":old,"native_save":current}
        data=tokens(raw,target,changes)
    return {"timing":report,"waveform_members_checked":len(left),
            "archive":write_members(native_save,destination,{rule["text_member"]:data})}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--recipe",type=Path,default=BASE/"evidence/revision-rule.json")
    commands=p.add_subparsers(dest="action",required=True)
    for name in ("inspect","rename","restore-timing"):
        cmd=commands.add_parser(name)
        cmd.add_argument("source",type=Path)
        if name=="restore-timing":
            cmd.add_argument("native_save",type=Path)
        cmd.add_argument("new_name")
        if name!="inspect":
            cmd.add_argument("new_output",type=Path)
    args=p.parse_args()
    try:
        rule=json.loads(args.recipe.read_text())
        if args.action=="inspect":
            info=replacements(args.source,rule,args.new_name)[1]
        elif args.action=="rename":
            info=edit(args.source,args.new_output,rule,args.new_name)
        else:
            info=restore(args.source,args.native_save,args.new_output,rule,args.new_name)
    except (KeyError,ValueError,OSError,subprocess.SubprocessError) as error:
        p.exit(2,str(error)+"\n")
    print(json.dumps(info,indent=2))
