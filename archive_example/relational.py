"""Learn a row's integer link to the lowest numbered recorded member from controlled edits."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
from zipfile import ZipFile

from archive_edit import changed_members, edit, entries, json_value, valid_labels
from json_field import differences


def numbered(names):
    groups = {}
    for name in names:
        if name.endswith("/"):
            continue
        for match in re.finditer(r"[0-9]+", name):
            prefix, suffix = name[:match.start()], name[match.end():]
            key = (prefix, suffix)
            number = int(match.group())
            group = groups.setdefault(key, {})
            if number in group and group[number] != name:
                group[number] = None
            else:
                group[number] = name
    return {k: sorted(v) for k, v in groups.items() if v and all(v.values())}


@dataclass
class Witness:
    document: object
    changed: set
    groups: dict
    old: str


def observation(pair):
    old, new = pair["old"], pair["new"]
    valid_labels(old, new)
    witness = None
    for name, x, y in changed_members(pair["before"], pair["after"]):
        a, b = json_value(x), json_value(y)
        if a is None or b is None:
            raise ValueError("A controlled rename also changed an unmodeled archive member")
        points = differences(a, b)
        if not points:
            continue
        if witness or any(a.nodes[p] != ("str", old) or b.nodes[p] != ("str", new) for p in points):
            raise ValueError("Expected only the requested old-to-new string changes in one member")
        with ZipFile(pair["before"]) as z:
            witness = name, Witness(a, points, numbered(entries(z)), old)
    if witness is None:
        raise ValueError("No demonstrated row edit")
    return witness


def array_roles(paths):
    possibilities = [{(p[:i], p[i+1:]) for i, item in enumerate(p) if isinstance(item, int)}
                     for p in paths]
    return set.intersection(*possibilities)


def integer_fields(doc, root, indices):
    possibilities = []
    for index in indices:
        row = root + (index,)
        possibilities.append({p[len(row):] for p, value in doc.nodes.items() if p[:len(row)] == row and value[0] == "int"})
    return set.intersection(*possibilities)


def target(witness, root, label, field, anchor):
    ids = witness.groups.get(anchor)
    if not ids:
        return None
    expected_id = ids[0]
    selected = set()
    for p, (kind, _) in witness.document.nodes.items():
        if kind != "object" or len(p) != len(root) + 1 or p[:-1] != root or not isinstance(p[-1], int):
            continue
        if witness.document.nodes.get(p + field) != ("int", expected_id):
            continue
        path = p + label
        if witness.document.nodes.get(path) != ("str", witness.old):
            return None
        selected.add(path)
    return selected or None


def fit(pairs):
    if not pairs:
        raise ValueError("Supply a controlled rename")
    observed = [observation(p) for p in pairs]
    metadata_names = {name for name, _ in observed}
    if len(metadata_names) != 1:
        raise ValueError("The examples changed different archive members")
    seen = [w for _, w in observed]
    roles = set.intersection(*(array_roles(w.changed) for w in seen))
    anchors = set.intersection(*({k for k, ids in w.groups.items() if len(ids) > 1} for w in seen))
    rules = []
    for root, label in roles:
        fields = set.intersection(*(integer_fields(w.document, root, {p[len(root)] for p in w.changed}) for w in seen))
        for field in fields:
            for anchor in anchors:
                if all(target(w, root, label, field, anchor) == w.changed for w in seen):
                    rules.append({"array": list(root), "label": list(label), "link": list(field),
                                  "prefix": anchor[0], "suffix": anchor[1]})
    if not rules:
        raise ValueError("No numbered-member link explains every controlled native change")
    return {"version": 1, "selection": "minimum recorded integer", "member": metadata_names.pop(),
            "rules": sorted(rules, key=lambda r: json.dumps(r, sort_keys=True))}


def resolve(model, source, old):
    if model.get("version") != 1 or model.get("selection") != "minimum recorded integer" or not model.get("rules"):
        raise ValueError("Unrecognized relational model")
    name = model["member"]
    with ZipFile(source) as z:
        inventory = entries(z)
        if name not in inventory or inventory[name].file_size > 8 * 1024 * 1024:
            raise ValueError("No supported learned metadata member")
        doc = json_value(z.read(inventory[name]))
        if doc is None:
            raise ValueError("Learned member no longer contains a supported JSON object")
        candidate = Witness(doc, set(), numbered(inventory), old)
    selections = []
    for rule in model["rules"]:
        paths = target(candidate, tuple(rule["array"]), tuple(rule["label"]), tuple(rule["link"]),
                       (rule["prefix"], rule["suffix"]))
        if not paths:
            raise ValueError("A surviving rule cannot identify rows with the complete asserted label")
        selections.append(paths)
    if any(s != selections[0] for s in selections[1:]):
        raise ValueError("Surviving numbered-member links identify different rows")
    return {"version": 1, "members": {name: {"kind": "json", "paths": sorted([list(p) for p in selections[0]], key=repr)}}}


def apply(model, source, destination, old, new):
    return edit(resolve(model, source, old), source, destination, old, new)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    tr = sub.add_parser("fit")
    tr.add_argument("examples", type=Path)
    tr.add_argument("model", type=Path)
    run = sub.add_parser("apply")
    run.add_argument("model", type=Path)
    run.add_argument("source", type=Path)
    run.add_argument("destination", type=Path)
    run.add_argument("--old", required=True)
    run.add_argument("--new", required=True)
    args = parser.parse_args()
    if args.action == "fit":
        from archive_edit import pairs_from
        pairs, noops = pairs_from(args.examples)
        if noops:
            parser.error("Use stable before/after native saves")
        model = fit(pairs)
        with args.model.open("x", encoding="utf8") as out:
            json.dump(model, out, indent=2)
            out.write("\n")
        print(len(model["rules"]), "consistent numbered-member links")
    else:
        saved = apply(json.loads(args.model.read_text()), args.source, args.destination, args.old, args.new)
        print(json.dumps(saved))
