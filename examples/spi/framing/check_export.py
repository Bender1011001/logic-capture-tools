"""Compare two framed SPI predictions to an on-grid Saleae Logic analyzer CSV, row by row."""
import argparse
from collections import Counter
import csv
from fractions import Fraction
from itertools import zip_longest
import json
from pathlib import Path


def reference_rows(path, rate, origin):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["name"] != "SPI":
                continue
            start = Fraction(row["start_time"]) * rate + origin
            stop = start + Fraction(row["duration"]) * rate
            if start.denominator != 1 or stop.denominator != 1:
                raise ValueError("A native timestamp falls between samples at the supplied rate and origin")
            values = [int(row[d], 0) for d in ("mosi", "miso")] if row["type"] == "result" else []
            yield (row["type"], int(start), int(stop), *values)


def predicted_rows(tx, rx):
    if any(model.get("schema") != "spi-framed-predictions/1" or model.get("status") != "predicted"
           for model in (tx, rx)):
        raise ValueError("Expected two resolved framed predictions")
    for send, receive in zip(tx["messages"], rx["messages"], strict=True):
        s, e = send["start_sample"], send["stop_sample"]
        if (s, e, send["status"]) != (receive["start_sample"], receive["stop_sample"], receive["status"]):
            raise ValueError("The predictions disagree on selection boundaries or status")
        if send["status"] == "clipped":
            continue
        if send["status"] == "clock_mismatch":
            yield ("error", s, e + 1)
            continue
        yield ("enable", s, s + 1)
        for a, b in zip(send["words"], receive["words"], strict=True):
            if (a["start_sample"], a["stop_sample"]) != (b["start_sample"], b["stop_sample"]):
                raise ValueError("The directions disagree on word boundaries")
            yield ("result", a["start_sample"], a["stop_sample"], a["value"], b["value"])
        yield ("disable", e, e + 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mosi", type=Path)
    parser.add_argument("miso", type=Path)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--rate", type=int, required=True, help="stored samples per second")
    parser.add_argument("--time-zero-sample", type=int, default=0, help="local sample index at native time zero")
    args = parser.parse_args()
    predictions = predicted_rows(json.loads(args.mosi.read_bytes()), json.loads(args.miso.read_bytes()))
    reference = reference_rows(args.csv, args.rate, args.time_zero_sample)
    counts = Counter()
    for index, (called, actual) in enumerate(zip_longest(predictions, reference)):
        if called != actual:
            raise SystemExit(f"SPI row {index + 1} differs. Prediction {called}, native export {actual}")
        counts[actual[0]] += 1
    if not counts:
        raise SystemExit("No SPI events to compare")
    print(f"{sum(counts.values())} native rows matched, including {counts['result']} words in each direction, "
          f"{counts['enable']} select assertions and {counts['disable']} deassertions.")


if __name__ == "__main__":
    main()
