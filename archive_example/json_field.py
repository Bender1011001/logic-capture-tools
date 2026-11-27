"""Locate JSON string tokens without reserializing their containing recording metadata."""

from dataclasses import dataclass
import json


@dataclass
class Document:
    text: str
    bom: bytes
    nodes: dict
    strings: dict


def parse(raw):
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    text = raw[len(bom):].decode("utf-8")
    decoder = json.JSONDecoder()
    nodes, strings = {}, {}

    def space(i):
        while i < len(text) and text[i] in " \t\n\r":
            i += 1
        return i

    def require(i, char):
        if i >= len(text) or text[i] != char:
            raise ValueError("Invalid JSON punctuation")
        return i + 1

    def visit(path, i):
        i = space(i)
        if i >= len(text):
            raise ValueError("Unexpected end of JSON")
        char = text[i]
        if char not in "[{":
            value, end = decoder.raw_decode(text, i)
            if text[i:end] in ("NaN", "Infinity", "-Infinity"):
                raise ValueError("Nonfinite JSON literal")
            nodes[path] = (type(value).__name__, value)
            if isinstance(value, str):
                strings[path] = (i, end)
            return end
        mapping = char == "{"
        close = "}" if mapping else "]"
        nodes[path] = ("object" if mapping else "array", None)
        i = space(i + 1)
        if i < len(text) and text[i] == close:
            return i + 1
        used = set()
        index = 0
        while True:
            if mapping:
                if i >= len(text) or text[i] != '"':
                    raise ValueError("Invalid JSON object key")
                key, end = decoder.raw_decode(text, i)
                if key in used:
                    raise ValueError("Duplicate JSON object key")
                used.add(key)
                i = require(space(end), ":")
            else:
                key = index
            end = space(visit(path + (key,), i))
            if end < len(text) and text[end] == close:
                return end + 1
            i = space(require(end, ","))
            index += 1

    end = space(visit((), 0))
    if end != len(text) or nodes[()][0] not in ("object", "array"):
        raise ValueError("Expected a complete JSON object or array")
    return Document(text, bom, nodes, strings)


def differences(a, b):
    if a.nodes.keys() != b.nodes.keys():
        raise ValueError("A controlled save changed JSON structure")
    if any(a.nodes[k][0] != b.nodes[k][0] for k in a.nodes):
        raise ValueError("A controlled save changed a JSON field type")
    return {p for p in a.nodes if a.nodes[p] != b.nodes[p]}


def replace(raw, paths, old, new):
    doc = parse(raw)
    spans = []
    target = dict(doc.nodes)
    for segments in paths:
        path = tuple(segments)
        if path not in doc.strings or doc.nodes[path] != ("str", old):
            raise ValueError("A learned JSON path lacks the complete expected old label")
        spans.append(doc.strings[path])
        target[path] = ("str", new)
    if not spans or len(spans) != len(set(spans)):
        raise ValueError("Expected distinct learned JSON string locations")
    new_token = json.dumps(new, ensure_ascii=False)
    text = doc.text
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + new_token + text[end:]
    output = doc.bom + text.encode("utf-8")
    if parse(output).nodes != target:
        raise ValueError("An unrelated JSON value changed")
    return output
