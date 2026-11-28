"""Learn chip-select framing and decode independently inside each observed selection."""

from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import zip_longest

from spi_inference import MODEL_SCHEMA, Rule, check_window, decode_indices, load_rules


FRAMED_MODEL = "spi-framed-model/1"


@dataclass(frozen=True)
class FrameRule:
    word: Rule
    select_pin: int
    active_level: int
    clock_idle: int


def load_framed(model):
    rows = model.get("candidates")
    if model.get("schema") != FRAMED_MODEL or not isinstance(rows, list) or not rows:
        raise ValueError("Expected a framed SPI model with at least one rule")
    if any(not isinstance(r, dict) or r.keys() != FrameRule.__dataclass_fields__.keys() for r in rows):
        raise ValueError("Malformed SPI framing rule")
    words = load_rules({"schema": MODEL_SCHEMA, "training_words": model.get("training_words"),
                        "candidates": [r["word"] for r in rows]})
    rules = []
    for word, row in zip(words, rows):
        pin, active, idle = row["select_pin"], row["active_level"], row["clock_idle"]
        if (type(pin) is not int or pin < 0 or pin in (word.clock_pin, word.data_pin)
                or any(type(n) is not int or n not in (0, 1) for n in (active, idle))):
            raise ValueError("Invalid SPI framing pin or polarity")
        rules.append(FrameRule(word, pin, active, idle))
    return rules


def selections(lane, active, start, stop):
    """Return observed select transitions. A missing or cropped endpoint is None."""
    edges = lane.edges
    index = bisect_right(edges, start)
    if (lane.initial ^ (index % 2)) == active:
        assertion = start if index and edges[index - 1] == start else None
        end = edges[index] if index < len(edges) and edges[index] <= stop else None
        yield assertion, end
        index += 1
    while index < len(edges) and edges[index] < stop:
        end = edges[index + 1] if index + 1 < len(edges) and edges[index + 1] <= stop else None
        yield edges[index], end
        index += 2


def clock_span(rule, clock, start, stop):
    # A simultaneous clock/select transition establishes the state at assertion.
    # Data sampling begins on the following clock edge and ends before deassertion.
    first = bisect_right(clock.edges, start)
    if (clock.initial ^ (first % 2)) != rule.clock_idle:
        return None
    length = bisect_left(clock.edges, stop, first) - first
    leading = "falling" if rule.clock_idle else "rising"
    phase = int(rule.word.clock_edge != leading)
    words = ((length + 1 - phase) // 2) // rule.word.word_bits
    return first, length, phase, words


def fits_clean_capture(rule, lanes, count):
    clock = lanes[rule.word.clock_pin]
    covered = messages = 0
    for start, stop in selections(lanes[rule.select_pin], rule.active_level, 0, count):
        if start is None or stop is None:
            continue
        span = clock_span(rule, clock, start, stop)
        if span is None:
            return False
        _, length, _, words = span
        if length:
            if not words or length > 2 * words * rule.word.word_bits:
                return False
            covered += length
            messages += 1
    return messages >= 2 and covered == len(clock.edges)


def fits_messages(rule, lanes, messages):
    select = lanes[rule.select_pin]
    for start, stop, expected in messages:
        index = bisect_left(select.edges, start)
        if (index + 1 >= len(select.edges) or select.edges[index] != start or select.edges[index + 1] != stop
                or (select.initial ^ ((index + 1) % 2)) != rule.active_level):
            return False
        span = clock_span(rule, lanes[rule.word.clock_pin], start, stop)
        if span is None or span[3] != expected:
            return False
    return True


def fit_framing(model, lanes, count, messages=()):
    if not isinstance(model, dict):
        raise ValueError("Expected an SPI model object")
    for start, stop, expected in messages:
        check_window(start, stop, count)
        if type(expected) is not int or expected < 0:
            raise ValueError("A message must give a nonnegative count of complete words")
    if model.get("schema") == FRAMED_MODEL:
        candidates = load_framed(model)
    else:
        candidates = (FrameRule(word, pin, level, idle) for word in load_rules(model)
                      for pin in sorted(lanes) if pin not in (word.clock_pin, word.data_pin)
                      for level in (0, 1) for idle in (0, 1))
    keep = []
    for rule in candidates:
        if not {rule.select_pin, rule.word.clock_pin, rule.word.data_pin} <= lanes.keys():
            raise ValueError("A pin required by the training model is missing")
        matches = fits_messages(rule, lanes, messages) if messages else fits_clean_capture(rule, lanes, count)
        if matches:
            keep.append(asdict(rule))
    if not keep:
        raise ValueError("No SPI framing rule fits the calibration evidence. Use --message for a known selection.")
    return {"schema": FRAMED_MODEL, "training_words": model["training_words"], "candidates": keep}


def message_stream(rule, lanes, start, stop):
    clock = lanes[rule.word.clock_pin]
    width = rule.word.word_bits
    for begin, end in selections(lanes[rule.select_pin], rule.active_level, start, stop):
        report = {"start_sample": begin, "stop_sample": end, "status": "clipped",
                  "trailing_clock_edges": None, "words": []}
        if begin is not None and end is not None:
            span = clock_span(rule, clock, begin, end)
            if span is None:
                report["status"] = "clock_mismatch"
            else:
                first, length, phase, words = span
                used = words * width * 2
                tail = max(0, length - used)
                report["trailing_clock_edges"] = tail
                report["status"] = "partial" if tail else ("decoded" if words else "empty")
                sampled = range(first + phase, first + used + phase, 2)
                for i, value in enumerate(decode_indices(rule.word, lanes, sampled)):
                    pos = first + i * 2 * width
                    last = min(pos + 2 * width, first + length) - 1
                    report["words"].append({"start_sample": clock.edges[pos], "stop_sample": clock.edges[last] + 1,
                                            "value": value})
        yield report


def merge_messages(group):
    first = group[0]
    if all(first == other for other in group[1:]):
        return first
    report = dict(first)
    def timing(message):
        return [(w["start_sample"], w["stop_sample"]) for w in message["words"]]

    expected = timing(first)
    if any(timing(other) != expected for other in group[1:]):
        report.update(status="ambiguous_timing", trailing_clock_edges=None, words=[])
        return report
    if any((r["status"], r["trailing_clock_edges"]) != (first["status"], first["trailing_clock_edges"])
           for r in group[1:]):
        report.update(status="ambiguous_timing", trailing_clock_edges=None)
    report["words"] = []
    for items in zip(*(r["words"] for r in group), strict=True):
        word = dict(items[0])
        if any(other["value"] != word["value"] for other in items[1:]):
            word["value"] = None
        report["words"].append(word)
    return report


def predict_frames(model, lanes, count, start=0, stop=None):
    stop = count if stop is None else stop
    check_window(start, stop, count)
    rules = load_framed(model)
    if any(not {r.word.clock_pin, r.word.data_pin, r.select_pin} <= lanes.keys() for r in rules):
        raise ValueError("A pin required by a retained SPI framing rule is missing")
    base = {"schema": "spi-framed-predictions/1", "candidates": len(rules), "start_sample": start, "stop_sample": stop}
    messages = []
    for group in zip_longest(*(message_stream(rule, lanes, start, stop) for rule in rules)):
        if any(m is None for m in group) or len({(m["start_sample"], m["stop_sample"]) for m in group}) != 1:
            return {**base, "status": "ambiguous", "reason": "Retained rules disagree on chip-select boundaries"}
        messages.append(merge_messages(group))
    counts = Counter(m["status"] for m in messages)
    unknown = sum(w["value"] is None for m in messages for w in m["words"])
    return {**base, "status": "ambiguous" if unknown or counts["ambiguous_timing"] else "predicted",
            "interval_status_counts": dict(counts), "word_count": sum(len(m["words"]) for m in messages),
            "ambiguous_words": unknown, "messages": messages}
