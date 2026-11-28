"""Learn a sampled SPI word layout from known values on a digital recording."""

import argparse
from array import array
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import islice, permutations
import json
from pathlib import Path
import re
import sys
from zipfile import BadZipFile, ZipFile
import zlib

from packed_witness import edges as packed_edges
from recording_compare import Capture, SaleaeCapture, read_capture


MODEL_SCHEMA = "spi-word-model/1"
MAX_WIDTH = 32


@dataclass(frozen=True)
class Lane:
    initial: int
    edges: array

    def clock_indices(self, start, stop, edge):
        first = bisect_left(self.edges, start)
        end = bisect_left(self.edges, stop, first)
        rising_parity = self.initial
        parity = rising_parity if edge == "rising" else 1 - rising_parity
        return range(first + (parity - first) % 2, end, 2)


def read_lanes(path):
    # Capture readers validate container geometry. The inference below receives
    # only physical pin numbers, levels and transition ticks.
    with ZipFile(path) as archive:
        capture = read_capture(path, archive, digital_only=True)
        if isinstance(capture, SaleaeCapture):
            return capture.stored, {pin: Lane(lane.initial, lane.edges)
                                    for pin, lane in capture.lanes.items()}
        if not isinstance(capture, Capture):
            raise ValueError("Unsupported digital capture")
        lanes = {}
        for pin, members in capture.members.items():
            transitions = packed_edges(archive, members, capture.stored, "lsb")
            first = next(transitions, None)
            if first is None or first[0] != 0:
                raise ValueError(f"Missing initial digital level on pin {pin}")
            lanes[pin] = Lane(first[1], array("Q", (tick for tick, _ in transitions)))
        return capture.stored, lanes


@dataclass(frozen=True)
class Rule:
    clock_pin: int
    data_pin: int
    clock_edge: str
    word_bits: int
    bit_order: str
    inverted: bool


@dataclass(frozen=True)
class Example:
    start: int
    stop: int
    words: tuple


def check_window(start, stop, count):
    if not 0 <= start < stop <= count:
        raise ValueError(f"Expected a nonempty sample window inside [0, {count})")


def decode_words(rule, lanes, start, stop):
    indices = lanes[rule.clock_pin].clock_indices(start, stop, rule.clock_edge)
    if len(indices) % rule.word_bits:
        raise ValueError("Window contains a partial SPI word for a retained rule")
    yield from decode_indices(rule, lanes, indices)


def decode_indices(rule, lanes, indices):
    clock = lanes[rule.clock_pin]
    data = lanes[rule.data_pin]
    value = 0
    for bit_index, index in enumerate(indices):
        tick = clock.edges[index]
        bit = data.initial ^ (bisect_right(data.edges, tick) % 2) ^ rule.inverted
        position = bit_index % rule.word_bits
        if rule.bit_order == "msb":
            value = (value << 1) | bit
        else:
            value |= bit << position
        if position == rule.word_bits - 1:
            yield value
            value = 0


def fit(lanes, count, examples):
    if not examples:
        raise ValueError("Supply at least one labelled calibration window")
    for example in examples:
        check_window(example.start, example.stop, count)
        if not example.words or any(type(w) is not int or not 0 <= w < 1 << MAX_WIDTH
                                    for w in example.words):
            raise ValueError("Supply one or more unsigned words of up to 32 bits per example")
    first = examples[0]
    highest = max(max(example.words) for example in examples)
    rules = []
    for clock_pin, data_pin in permutations(sorted(lanes), 2):
        clock = lanes[clock_pin]
        for edge in ("rising", "falling"):
            edge_count = len(clock.clock_indices(first.start, first.stop, edge))
            width, remainder = divmod(edge_count, len(first.words))
            if remainder or not 1 <= width <= MAX_WIDTH or highest >= 1 << width:
                continue
            if any(len(clock.clock_indices(e.start, e.stop, edge)) != width * len(e.words)
                   for e in examples[1:]):
                continue
            for order in ("msb", "lsb") if width > 1 else ("msb",):
                for inverted in (False, True):
                    rule = Rule(clock_pin, data_pin, edge, width, order, inverted)
                    if all(tuple(decode_words(rule, lanes, e.start, e.stop)) == tuple(e.words)
                           for e in examples):
                        rules.append(rule)
    if not rules:
        raise ValueError("No SPI layout fits all the known words in the supplied windows")
    return {"schema": MODEL_SCHEMA, "training_words": sum(len(e.words) for e in examples),
            "candidates": [asdict(rule) for rule in rules]}


def load_rules(model):
    if not isinstance(model, dict) or model.get("schema") != MODEL_SCHEMA:
        raise ValueError("Unsupported SPI model schema")
    if type(model.get("training_words")) is not int or model["training_words"] < 1:
        raise ValueError("SPI model must describe a positive number of labelled words")
    rows = model.get("candidates")
    if not isinstance(rows, list) or not rows:
        raise ValueError("SPI model must contain at least one candidate")
    rules = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() != Rule.__dataclass_fields__.keys():
            raise ValueError("Malformed SPI candidate fields")
        rule = Rule(**row)
        if (any(type(n) is not int or n < 0 for n in (rule.clock_pin, rule.data_pin))
                or rule.clock_pin == rule.data_pin or type(rule.word_bits) is not int
                or not 1 <= rule.word_bits <= MAX_WIDTH or type(rule.inverted) is not bool
                or rule.clock_edge not in ("rising", "falling") or rule.bit_order not in ("msb", "lsb")):
            raise ValueError("Invalid SPI candidate")
        rules.append(rule)
    return rules


def word_streams(rules, lanes, count, start, stop):
    check_window(start, stop, count)
    streams = []
    word_count = None
    for rule in rules:
        if rule.clock_pin not in lanes or rule.data_pin not in lanes:
            raise ValueError("A pin required by a retained SPI rule is missing")
        indices = lanes[rule.clock_pin].clock_indices(start, stop, rule.clock_edge)
        size, partial = divmod(len(indices), rule.word_bits)
        if partial:
            raise ValueError("Window contains a partial SPI word for a retained rule")
        if word_count is not None and size != word_count:
            raise ValueError("Retained SPI rules disagree on the number of words")
        word_count = size
        streams.append(decode_words(rule, lanes, start, stop))
    if not word_count:
        raise ValueError("No SPI clock edges for a retained layout in the requested window")
    return word_count, streams


def predict(model, lanes, count, start=0, stop=None):
    stop = count if stop is None else stop
    rules = load_rules(model)
    word_count, streams = word_streams(rules, lanes, count, start, stop)
    words = []
    for alternatives in zip(*streams, strict=True):
        words.append(alternatives[0] if all(x == alternatives[0] for x in alternatives) else None)
    unknown = words.count(None)
    return {"schema": "spi-word-predictions/1", "status": "ambiguous" if unknown else "predicted",
            "candidates": len(rules), "start_sample": start, "stop_sample": stop,
            "word_count": word_count, "ambiguous_words": unknown, "words": words}


def probe(model, lanes, count, start=0, stop=None):
    """Ask for the single word that best separates the remaining rules in the worst case."""
    rules = load_rules(model)
    stop = count if stop is None else stop
    _, streams = word_streams(rules, lanes, count, start, stop)
    best = None
    answer = {"status": "no_disagreement", "candidates": len(rules),
              "start_sample": start, "stop_sample": stop}
    if len(rules) == 1:
        return answer
    for index, values in enumerate(zip(*streams, strict=True)):
        groups = Counter(values)
        if len(groups) < 2:
            continue
        score = (max(groups.values()), sum(n*n for n in groups.values()))
        if best is None or score < best:
            best = score
            answer.update(status="observation_requested", word_index=index, worst_case_remaining=score[0],
                          alternatives=[{"value": val, "rules": n} for val, n in sorted(groups.items())])
    return answer


def refine(model, lanes, count, index, value, start=0, stop=None):
    rules = load_rules(model)
    stop = count if stop is None else stop
    size, streams = word_streams(rules, lanes, count, start, stop)
    if not 0 <= index < size:
        raise ValueError(f"Word index must be inside [0, {size}) in the supplied window")
    keep = [asdict(rule) for rule, stream in zip(rules, streams)
            if next(islice(stream, index, index + 1)) == value]
    if not keep:
        raise ValueError("The observed word contradicts every retained rule")
    return {**model, "training_words": model["training_words"] + 1, "candidates": keep}


def hex_word(token):
    if not re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{1,8}", token):
        raise ValueError("Label words must be hexadecimal values of up to 32 bits")
    return int(token, 16)


def parse_example(spec):
    start, stop, text = spec
    tokens = text.split()
    return Example(int(start), int(stop), tuple(hex_word(token) for token in tokens))


def main(argv):
    from spi_framing import FRAMED_MODEL, fit_framing, predict_frames

    parser = argparse.ArgumentParser(prog="recording-compare --spi", description=__doc__)
    subs = parser.add_subparsers(dest="operation", required=True)
    learn = subs.add_parser("fit", help="infer layouts from complete, labelled word windows")
    learn.add_argument("capture", type=Path)
    learn.add_argument("--example", nargs=3, action="append", required=True,
                       metavar=("START", "STOP", "HEX_WORDS"), help="half-open sample window and known words")
    framing = subs.add_parser("fit-framing", help="learn chip select and message boundaries on a teaching capture")
    framing.add_argument("model", type=Path, help="word model or previously learned framed model")
    framing.add_argument("capture", type=Path)
    framing.add_argument("--message", nargs=3, type=int, action="append", metavar=("START", "STOP", "COUNT"),
                         help="observed assertion, deassertion and number of complete words")
    predict_cmd = subs.add_parser("predict", help="decode unlabelled words using a saved model")
    probe_cmd = subs.add_parser("probe", help="choose a word to label where retained rules disagree")
    refine_cmd = subs.add_parser("refine", help="narrow a model using one observed word")
    for command in (predict_cmd, probe_cmd, refine_cmd):
        command.add_argument("model", type=Path)
        command.add_argument("capture", type=Path)
        command.add_argument("--start", type=int, default=0, help="first included sample")
        command.add_argument("--stop", type=int, help="first excluded sample")
    refine_cmd.add_argument("word_index", type=int, help="zero-based index in the selected window")
    refine_cmd.add_argument("hex_value", help="value independently observed at that word")
    args = parser.parse_args(argv)
    try:
        count, lanes = read_lanes(args.capture)
        if args.operation == "fit":
            result = fit(lanes, count, [parse_example(spec) for spec in args.example])
        else:
            model = json.loads(args.model.read_bytes())
            if args.operation == "fit-framing":
                result = fit_framing(model, lanes, count, args.message or ())
            elif args.operation == "predict" and isinstance(model, dict) and model.get("schema") == FRAMED_MODEL:
                result = predict_frames(model, lanes, count, args.start, args.stop)
            elif args.operation == "refine":
                result = refine(model, lanes, count, args.word_index, hex_word(args.hex_value), args.start, args.stop)
            else:
                operation = probe if args.operation == "probe" else predict
                result = operation(model, lanes, count, args.start, args.stop)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, BadZipFile,
            RuntimeError, zlib.error) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}))
        return 2
    print(json.dumps(result))
    return 2 if result.get("status") == "ambiguous" else 0
