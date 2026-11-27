"""Identify a supported I²C clock/data pair using only an anonymous offline transition stream."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import struct


@dataclass(frozen=True)
class Trace:
    rate: int
    mask: int
    frames: int
    events: tuple


def read(path):
    with path.open("rb") as src:
        head = src.read(36)
        if len(head) != 36:
            raise ValueError("Incomplete anonymous signal header")
        magic, rate, pins, frames, count = struct.unpack("<8sQIQQ", head)
        if magic != b"SREDGE1\0" or not rate or not frames or pins.bit_count() not in range(2, 17):
            raise ValueError("Invalid anonymous digital signal description")
        records = src.read()
    if not count or len(records) != count * 12:
        raise ValueError("Transition count disagrees with the anonymous stream")
    events = tuple(struct.iter_unpack("<QI", records))
    if events[0][0] != 0 or events[-1][0] >= frames:
        raise ValueError("Initial state or last transition falls outside sampling interval")
    previous = -1
    for frame, bits in events:
        if frame <= previous or bits & ~pins:
            raise ValueError("Unordered transition or undeclared physical input")
        previous = frame
    return Trace(rate, pins, frames, events)


def evaluate(trace, clock, data):
    clk, sda = 1 << clock, 1 << data
    previous = trace.events[0][1]
    active = False
    rising = simultaneous_rising = valid_bytes = ack_bytes = transactions = invalid_segments = 0
    starts = stops = 0
    bits = []
    examples = []
    first_rise = start_frame = None

    def close(frame):
        nonlocal valid_bytes, ack_bytes, transactions, invalid_segments
        full, remainder = divmod(len(bits), 9)
        if full and remainder in (0, 1):
            valid_bytes += full
            ack_bytes += sum(not b for b in bits[8:full * 9:9])
            transactions += 1
            if len(examples) < 3:
                value = sum(int(bit) << (7 - i) for i, bit in enumerate(bits[:8]))
                examples.append({"start_sample": start_frame, "first_rising_sample": first_rise,
                                 "boundary_sample": frame, "address_byte": value, "bytes": full})
        elif bits:
            invalid_segments += 1

    for frame, state in trace.events[1:]:
        changed = state ^ previous
        if changed & sda and state & previous & clk:
            if active:
                close(frame)
            if state & sda:
                stops += 1
                active = False
            else:
                starts += 1
                active = True
                start_frame = frame
            bits = []
            first_rise = None
        if changed & clk and state & clk:
            rising += 1
            if changed & sda:
                simultaneous_rising += 1
            if active:
                if first_rise is None:
                    first_rise = frame
                bits.append(bool(state & sda))
        previous = state
    coverage = (9 * valid_bytes / rising) if rising else 0.0
    passes = (transactions >= 1 and valid_bytes >= 2 and ack_bytes >= 1 and coverage >= .70
              and invalid_segments <= transactions // 3 and simultaneous_rising <= rising // 20)
    return {"scl": clock, "sda": data, "passes": passes, "closed_segments": transactions,
            "complete_bytes": valid_bytes, "acknowledged_bytes": ack_bytes, "rising_edges": rising,
            "covered_fraction": round(coverage, 6), "invalid_segments": invalid_segments,
            "simultaneous_data_rises_or_falls_at_clock_rise": simultaneous_rising,
            "start_edges": starts, "stop_edges": stops, "examples": examples}


def identify(trace):
    counts = {pin: 0 for pin in range(32) if trace.mask & (1 << pin)}
    previous = trace.events[0][1]
    for _, state in trace.events[1:]:
        changes = previous ^ state
        while changes:
            flag = changes & -changes
            counts[flag.bit_length() - 1] += 1
            changes ^= flag
        previous = state
    # At least 18 rising edges for two complete bytes. Both SDA edges of a
    # single start/stop are necessary for a closed exchange.
    trials = [evaluate(trace, c, d) for c in counts if counts[c] >= 35
              for d in counts if d != c and counts[d] >= 2]
    trials.sort(key=lambda t: (t["passes"], t["complete_bytes"], t["covered_fraction"]), reverse=True)
    accepted = [r for r in trials if r["passes"]]
    decision = "identified" if len(accepted) == 1 else "ambiguous" if accepted else "no qualifying I2C pair"
    return {"decision": decision, "pair": [accepted[0]["scl"], accepted[0]["sda"]] if len(accepted) == 1 else None,
            "samples": trace.frames, "sample_rate": trace.rate, "physical_edge_counts": counts,
            "qualified_pairs": [[r["scl"], r["sda"]] for r in accepted], "top_candidates": trials[:3]}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("anonymous_edges", type=Path)
    args = cli.parse_args()
    print(json.dumps(identify(read(args.anonymous_edges)), indent=2))
