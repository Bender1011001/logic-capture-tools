"""Learn a bounded metadata field edit from exact, user-labelled before/after files."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Sequence


class Refusal(ValueError):
    """The evidence does not identify one applicable byte edit."""


@dataclass(frozen=True)
class Example:
    before: bytes
    after: bytes
    old: str
    new: str


@dataclass(frozen=True)
class Key:
    key: str
    separator: str
    section: str | None


@dataclass(frozen=True)
class Row:
    signatures: tuple[tuple[str, ...], ...]
    counts: tuple[int, ...]
    rank: int | None
    column: int | None
    literal: str | None


@dataclass(frozen=True)
class Binary:
    encoding: str
    left_hex: str
    terminator_hex: str
    counts: tuple[int, ...]
    rank: int


Rule = Key | Row | Binary
RULE_NAMES = {Key: "key", Row: "row", Binary: "binary"}
MAX_LABEL = 4096
MAX_COLUMNS = 32
MAX_ANCHOR = 24
MAX_SLOTS = 4096
REPAIRS = {
    "raw": (0, "big"), "u8": (1, "big"),
    "u16be": (2, "big"), "u16le": (2, "little"),
    "u32be": (4, "big"), "u32le": (4, "little"),
}


@dataclass(frozen=True)
class Model:
    mode: str
    length_change_seen: bool
    rules: tuple[Rule, ...]

    def to_dict(self):
        return {"version": 1, "mode": self.mode, "length_change_seen": self.length_change_seen,
                "rules": [{"kind": RULE_NAMES[type(rule)], **asdict(rule)} for rule in self.rules]}

    @classmethod
    def from_dict(cls, obj):
        if obj.get("version") != 1 or obj.get("mode") not in ("text", "binary"):
            raise Refusal("unrecognized model version or mode")
        if type(obj.get("length_change_seen")) is not bool or not obj.get("rules"):
            raise Refusal("incomplete model")
        rules = []
        for item in obj["rules"]:
            data = dict(item)
            kind = data.pop("kind")
            if kind == "key" and obj["mode"] == "text":
                rule = Key(**data)
                if not rule.key or rule.separator not in ("=", ":", "|"):
                    raise Refusal("invalid key rule")
            elif kind == "row" and obj["mode"] == "text":
                data["signatures"] = tuple(tuple(s) for s in data["signatures"])
                data["counts"] = tuple(data["counts"])
                rule = Row(**data)
                widths = {len(s) for s in rule.signatures}
                if len(widths) != 1 or not 1 <= next(iter(widths)) <= MAX_COLUMNS:
                    raise Refusal("invalid row signature")
                if rule.rank is None:
                    if not isinstance(rule.column, int) or not 0 <= rule.column < next(iter(widths)) or not rule.literal:
                        raise Refusal("invalid row discriminator")
                elif rule.column is not None or rule.literal is not None or rule.rank < 0:
                    raise Refusal("invalid row rank")
            elif kind == "binary" and obj["mode"] == "binary":
                data["counts"] = tuple(data["counts"])
                rule = Binary(**data)
                left = bytes.fromhex(rule.left_hex)
                end = bytes.fromhex(rule.terminator_hex)
                if (rule.encoding not in REPAIRS or not _usable_anchor(left) or rule.rank < 0
                        or (rule.encoding == "raw" and (len(end) != 1 or 32 <= end[0] <= 126))
                        or (rule.encoding != "raw" and end)):
                    raise Refusal("invalid binary field rule")
            else:
                raise Refusal("model includes an unsupported field rule")
            if isinstance(rule, (Row, Binary)):
                if not rule.counts or any(type(n) is not int or not 1 <= n <= MAX_SLOTS for n in rule.counts):
                    raise Refusal("invalid learned record counts")
            rules.append(rule)
        return cls(obj["mode"], obj["length_change_seen"], tuple(rules))


LINE = re.compile(rb"[^\r\n]+")
TOKEN = re.compile(rb"[^ \t]+")
KEY_WORD = rb"[A-Za-z_][A-Za-z0-9_./-]*"
KEY_LINE = re.compile(rb"[ \t]*(" + KEY_WORD + rb"(?: +" + KEY_WORD
                      + rb"){0,7}(?: +[0-9]+)?)[ \t]*([=:|])[ \t]*(.*?)[ \t]*")
SECTION = re.compile(rb"[ \t]*\[([^\[\]]{1,256})\][ \t]*")
NUMBER = re.compile(rb"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
FILE_TOKEN = re.compile(rb"(?:[^ \t/\\]+[/\\])*[A-Za-z0-9_.+-]+\.([A-Za-z][A-Za-z0-9_-]{0,15})")
ROLE = re.compile(rb"[A-Za-z_][A-Za-z0-9_-]{0,63}")
NON_TEXT = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
NON_ASCII_PRINT = re.compile(rb"[^\x20-\x7e]")


def _valid_label(value):
    return (0 < len(value) <= MAX_LABEL and not NON_ASCII_PRINT.search(value)
            and not value.startswith(b" ") and not value.endswith(b" "))


def _label(value):
    if not isinstance(value, str):
        raise Refusal("labels must be strings")
    result = value.encode("ascii", "replace")
    if not value.isascii() or not _valid_label(result):
        raise Refusal(f"labels require 1 to {MAX_LABEL} printable ASCII bytes, without outer spaces")
    return result


def _is_text(data):
    if NON_TEXT.search(data):
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _common_edge(a, b, reverse=False):
    """Use block comparisons so scanning a large unchanged sample payload stays cheap."""
    limit = min(len(a), len(b))
    count = 0
    while count < limit:
        size = min(65536, limit - count)
        if reverse:
            u = a[len(a) - count - size:len(a) - count]
            v = b[len(b) - count - size:len(b) - count]
        else:
            u, v = a[count:count + size], b[count:count + size]
        if u != v:
            if reverse:
                u, v = reversed(u), reversed(v)
            return count + next(i for i, (x, y) in enumerate(zip(u, v)) if x != y)
        count += size
    return count


def _length(n, encoding):
    width, order = REPAIRS[encoding]
    if not width:
        return b""
    if n >= 1 << (width * 8):
        raise Refusal(f"{n} bytes exceed demonstrated encoding {encoding}")
    return n.to_bytes(width, order)


def _witnesses(example, old, new, encodings):
    """Collect every allowed representation/location that reproduces *all* observed bytes."""
    before, after = example.before, example.after
    if len(after) - len(before) != len(new) - len(old):
        raise Refusal("pair changes storage beyond the demonstrated field representations")
    left = _common_edge(before, after)
    right = _common_edge(before, after, reverse=True)
    start = max(0, len(before) - right - len(old))
    last = min(len(before) - len(old), left + 4)
    witnesses = {}
    while start <= last:
        pos = before.find(old, start, last + len(old))
        if pos < 0:
            break
        if after[pos:pos + len(new)] == new:
            for enc in encodings:
                width = REPAIRS[enc][0]
                if not 0 <= pos - width <= left:
                    continue
                if width and max(len(old), len(new)) >= 1 << (width * 8):
                    continue
                if (before[pos - width:pos] == _length(len(old), enc)
                        and after[pos - width:pos] == _length(len(new), enc)):
                    if enc in witnesses:
                        raise Refusal("multiple splice locations reproduce a training pair; use less repetitive labels")
                    witnesses[enc] = pos
        start = pos + 1
    if not witnesses:
        raise Refusal("no single supported splice reproduces the complete controlled pair")
    return witnesses


@dataclass(frozen=True)
class Slot:
    start: int
    end: int
    prefix: tuple[bytes, ...] = ()


def _lines(data):
    section = None
    for match in LINE.finditer(data):
        line = match[0]
        heading = SECTION.fullmatch(line)
        if heading:
            section = heading[1].decode("utf-8")
        yield match.start(), line, section


def _key_slots(rule, data):
    slots = []
    for offset, line, section in _lines(data):
        if rule.section is not None and rule.section != section:
            continue
        match = KEY_LINE.fullmatch(line)
        if match and (match[1].decode("ascii"), match[2].decode("ascii")) == (rule.key, rule.separator):
            slots.append(Slot(offset + match.start(3), offset + match.end(3)))
    return slots


def _family(token):
    if NUMBER.fullmatch(token):
        return "number"
    filename = FILE_TOKEN.fullmatch(token)
    if filename:
        return "file:" + filename[1].lower().decode("ascii")
    punct = sorted({c for c in token if not (48 <= c <= 57 or 65 <= c <= 90 or 97 <= c <= 122)})
    if not punct:
        return "word"
    return "punct:" + bytes(punct).hex()


def _row_tokens(line):
    if line.lstrip(b" \t").startswith((b"#", b";")) or SECTION.fullmatch(line):
        return []
    return list(TOKEN.finditer(line))


def _row_slots(signatures, data):
    width = len(signatures[0])
    slots = []
    for offset, line, _ in _lines(data):
        tokens = _row_tokens(line)
        if len(tokens) <= width:
            continue
        prefix = tuple(t[0] for t in tokens[:width])
        if tuple(_family(t) for t in prefix) in signatures:
            slots.append(Slot(offset + tokens[width].start(), offset + tokens[-1].end(), prefix))
    return slots


def _text_description(data, pos, old):
    for offset, line, section in _lines(data):
        if not offset <= pos < offset + len(line):
            continue
        start, end = pos - offset, pos - offset + len(old)
        keyed = KEY_LINE.fullmatch(line)
        if keyed and keyed.span(3) == (start, end):
            return Key(keyed[1].decode("ascii"), keyed[2].decode("ascii"), section)
        tokens = _row_tokens(line)
        if tokens and tokens[-1].end() == end:
            for k, token in enumerate(tokens[:MAX_COLUMNS + 1]):
                if token.start() == start and k:
                    return tuple(_family(t[0]) for t in tokens[:k])
        break
    raise Refusal("the control does not change an entire keyed value or whitespace-row suffix")


def _text_rules(examples, positions, olds):
    descriptions = [_text_description(e.before, p, o) for e, p, o in zip(examples, positions, olds)]
    if all(isinstance(d, Key) for d in descriptions):
        first = descriptions[0]
        if not all((d.key, d.separator) == (first.key, first.separator) for d in descriptions):
            raise Refusal("labelled examples select different text keys")
        candidates = [Key(first.key, first.separator, None)]
        if first.section is not None and all(d.section == first.section for d in descriptions):
            candidates.append(first)
        return [rule for rule in candidates
                if all(len(_key_slots(rule, e.before)) == 1 for e in examples)]
    if any(isinstance(d, Key) for d in descriptions) or len({len(d) for d in descriptions}) != 1:
        raise Refusal("controls select incompatible text layouts or field columns")
    signatures = tuple(sorted(set(descriptions)))
    groups = [_row_slots(signatures, e.before) for e in examples]
    counts = tuple(sorted({len(group) for group in groups}))
    if not counts or not 1 <= counts[0] or counts[-1] > MAX_SLOTS:
        raise Refusal("row group outside supported bounds")
    ranks = [next(i for i, s in enumerate(group) if s.start == p) for group, p in zip(groups, positions)]
    targets = [group[i] for group, i in zip(groups, ranks)]
    rules = []
    if len(set(ranks)) == 1:
        rules.append(Row(signatures, counts, ranks[0], None, None))
    for col, label in enumerate(targets[0].prefix):
        if ROLE.fullmatch(label) and all(t.prefix[col] == label for t in targets):
            if all(sum(s.prefix[col] == label for s in group) == 1 for group in groups):
                rules.append(Row(signatures, counts, None, col, label.decode("ascii")))
    return rules


def _usable_anchor(anchor):
    return 2 <= len(anchor) <= MAX_ANCHOR and any(c not in (0, 32, 255) for c in anchor)


def _binary_slots(encoding, left, terminator, data):
    width, order = REPAIRS[encoding]
    slots = []
    cursor = 0
    while True:
        marker = data.find(left, cursor)
        if marker < 0:
            return slots
        prefix = marker + len(left)
        start = prefix + width
        if width:
            if start > len(data):
                raise Refusal("truncated learned length prefix")
            end = start + int.from_bytes(data[prefix:start], order)
        else:
            end = data.find(terminator, start, start + MAX_LABEL + 1)
        if not start < end <= min(len(data), start + MAX_LABEL) or not _valid_label(data[start:end]):
            raise Refusal("a learned binary marker has no bounded ASCII field")
        slots.append(Slot(start, end))
        if len(slots) > MAX_SLOTS:
            raise Refusal("too many binary marker occurrences")
        cursor = marker + 1


def _binary_rule(encoding, examples, positions, olds):
    width = REPAIRS[encoding][0]
    prefixes = [e.before[max(0, p - width - MAX_ANCHOR):p - width] for e, p in zip(examples, positions)]
    first = prefixes[0]
    n = min(_common_edge(first, other, reverse=True) for other in prefixes)
    left = first[-n:] if n else b""
    if not _usable_anchor(left):
        raise Refusal("no stable binary marker immediately before the field representation")
    terminator = b""
    if not width:
        ends = {e.before[p + len(o):p + len(o) + 1] for e, p, o in zip(examples, positions, olds)}
        if len(ends) != 1:
            raise Refusal("raw binary strings have different terminators")
        terminator = ends.pop()
        if len(terminator) != 1 or 32 <= terminator[0] <= 126:
            raise Refusal("raw binary strings need a demonstrated nonprintable terminator")
    groups = [_binary_slots(encoding, left, terminator, e.before) for e in examples]
    ranks = []
    for group, pos, old in zip(groups, positions, olds):
        matching = [i for i, s in enumerate(group) if (s.start, s.end) == (pos, pos + len(old))]
        if len(matching) != 1:
            raise Refusal("binary marker does not identify the complete labelled field")
        ranks.append(matching[0])
    if len(set(ranks)) != 1:
        raise Refusal("field order differs across the binary examples")
    return Binary(encoding, left.hex(), terminator.hex(), tuple(sorted({len(g) for g in groups})), ranks[0])


def _locate(rule, data):
    if isinstance(rule, Key):
        slots = _key_slots(rule, data)
        if len(slots) != 1:
            raise Refusal(f"learned key {rule.key!r} selects {len(slots)} fields")
        return slots[0], "raw"
    if isinstance(rule, Row):
        slots = _row_slots(rule.signatures, data)
        encoding = "raw"
    else:
        slots = _binary_slots(rule.encoding, bytes.fromhex(rule.left_hex), bytes.fromhex(rule.terminator_hex), data)
        encoding = rule.encoding
    if len(slots) not in rule.counts:
        raise Refusal(f"observed {len(slots)} matching records; training counts were {list(rule.counts)}")
    if rule.rank is not None:
        if not 0 <= rule.rank < len(slots):
            raise Refusal("learned record rank is unavailable")
        return slots[rule.rank], encoding
    matching = [s for s in slots if s.prefix[rule.column].decode("ascii", "replace") == rule.literal]
    if len(matching) != 1:
        raise Refusal(f"row discriminator {rule.literal!r} selects {len(matching)} fields")
    return matching[0], encoding


def _rewrite(model, data, old, new):
    result = None
    selected = None
    for rule in model.rules:
        slot, encoding = _locate(rule, data)
        if data[slot.start:slot.end] != old:
            raise Refusal("the structurally selected field does not contain the requested complete old label")
        if selected is not None and slot.start != selected:
            raise Refusal("learned selectors choose different field locations; add a discriminating control")
        length = _length(len(new), encoding)
        proposed = data[:slot.start - len(length)] + length + new + data[slot.end:]
        if result is not None and proposed != result:
            raise Refusal("learned repairs disagree on the output bytes; add a discriminating control")
        result, selected = proposed, slot.start
    if result is None:
        raise Refusal("no rule selected a field")
    return result


def apply(model: Model, input_bytes: bytes, old: str, new: str) -> bytes:
    """Return new bytes on unanimous, reversible selection. Never changes the input."""
    old_bytes, new_bytes = _label(old), _label(new)
    if old_bytes == new_bytes:
        raise Refusal("old and new labels must differ")
    if not model.length_change_seen and len(old_bytes) != len(new_bytes):
        raise Refusal("a length-changing control is required before a variable-length edit")
    is_text = model.mode == "text"
    if _is_text(input_bytes) != is_text:
        raise Refusal("input byte layout differs from the training mode")
    output = _rewrite(model, input_bytes, old_bytes, new_bytes)
    if _is_text(output) != is_text or _rewrite(model, output, new_bytes, old_bytes) != input_bytes:
        raise Refusal("proposed output does not reparse and reverse byte-exactly")
    return output


def fit(examples: Sequence[Example]) -> Model:
    """Fit one field role. Each pair must demonstrate an isolated edit of that role."""
    examples = tuple(examples)
    if not examples:
        raise Refusal("at least one labelled before/after pair is required")
    olds, news = zip(*[(_label(e.old), _label(e.new)) for e in examples])
    if any(o == n for o, n in zip(olds, news)):
        raise Refusal("each training pair needs distinct old and new labels")
    modes = {_is_text(blob) for e in examples for blob in (e.before, e.after)}
    if len(modes) != 1:
        raise Refusal("training pairs mix incompatible text and binary layouts")
    text_mode = modes.pop()
    encodings = ("raw",) if text_mode else tuple(REPAIRS)
    witnesses = [_witnesses(e, o, n, encodings) for e, o, n in zip(examples, olds, news)]
    if text_mode:
        rules = _text_rules(examples, [w["raw"] for w in witnesses], olds)
    else:
        rules = []
        failures = []
        common = [enc for enc in encodings if all(enc in witness for witness in witnesses)]
        for enc in common:
            try:
                rules.append(_binary_rule(enc, examples, [w[enc] for w in witnesses], olds))
            except Refusal as exc:
                failures.append(f"{enc}: {exc}")
        if not rules and failures:
            raise Refusal("no usable binary locator (" + " | ".join(failures) + ")")
    if not rules:
        raise Refusal("no consistent field locator and repair; add an independently varied control")
    model = Model("text" if text_mode else "binary", any(len(o) != len(n) for o, n in zip(olds, news)), tuple(rules))
    for e in examples:
        if apply(model, e.before, e.old, e.new) != e.after:
            raise Refusal("model did not reproduce the complete training output")
    return model


def _publish(path, data):
    """Atomically publish a new file and leave pre-existing destinations alone."""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".field-edit-", delete=False) as tmp:
        temporary = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
        except BaseException:
            tmp.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        if os.name == "nt":
            os.rename(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    train = sub.add_parser("fit", help="fit one field role from a JSON example manifest")
    train.add_argument("manifest", type=Path)
    train.add_argument("model", type=Path)
    edit = sub.add_parser("apply", help="write a new edited file after unanimous selection")
    edit.add_argument("model", type=Path)
    edit.add_argument("input", type=Path)
    edit.add_argument("output", type=Path)
    edit.add_argument("--old", required=True)
    edit.add_argument("--new", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "fit":
            manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
            root = args.manifest.parent
            examples = [Example((root / e["before"]).read_bytes(), (root / e["after"]).read_bytes(),
                                e["old"], e["new"]) for e in manifest["examples"]]
            model = fit(examples)
            _publish(args.model, (json.dumps(model.to_dict(), indent=2) + "\n").encode("utf-8"))
            print(f"Fit {len(model.rules)} rule(s) to {len(examples)} complete pair(s).")
        else:
            model = Model.from_dict(json.loads(args.model.read_text(encoding="utf-8-sig")))
            data = apply(model, args.input.read_bytes(), args.old, args.new)
            _publish(args.output, data)
            print(f"Wrote {len(data)} bytes using {len(model.rules)} agreeing rule(s).")
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
