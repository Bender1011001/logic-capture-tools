"""Read the sampled digital interval directly from a Saleae Logic 2 recording."""

from array import array
from dataclasses import dataclass
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import struct

from archive_edit import entries


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unpack(stream, layout):
    size = struct.calcsize(layout)
    data = stream.read(size)
    require(len(data) == size, "Incomplete Saleae channel record")
    return struct.unpack(layout, data)


def payload(stream, size, member_size):
    require(0 < size <= member_size - stream.tell(), "Saleae block length exceeds its channel member")
    data = stream.read(size)
    require(len(data) == size, "Incomplete Saleae block data")
    return data


def runs(data):
    offset = 0
    while offset < len(data):
        start = offset
        lead = data[offset]
        offset += 1
        require(lead < 128, "Unsupported non-RLE Saleae digital block")
        duration = lead & 63
        if lead & 64:
            while True:
                require(offset < len(data) and offset - start <= 9, "Invalid Saleae run length")
                part = data[offset]
                offset += 1
                duration = (duration << 7) | (part & 127)
                if part < 128:
                    break
        yield start, duration + 1


def block(stream, version, rate, size):
    if version == 1:
        lo, hi, samples, clock, encoding, length = unpack(stream, "<6Q")
        require(samples == hi - lo and clock == rate and encoding == 1, "Unsupported Saleae digital block header")
        data = payload(stream, length, size)
        count, = unpack(stream, "<Q")
        lookup = payload(stream, count * 20, size)
        anchors = iter(struct.iter_unpack("<QQI", lookup))
        first = next(anchors)
        require(first[:2] == (0, 0), "Missing initial Saleae lookup state")
        initial = first[2]
    else:
        lo, hi, initial, encoding, length = unpack(stream, "<QQBBQ")
        require(encoding == 0, "Unsupported Saleae digital block encoding")
        data = payload(stream, length, size)
        anchors = iter(())
    require(hi > lo and initial in (0, 1), "Invalid Saleae digital interval or state")
    return lo, hi, initial, data, anchors


@dataclass
class DigitalLane:
    rate: int
    epoch_ms: Fraction
    first: int
    stop: int
    initial: int
    edges: array


def read_lane(archive, member):
    with archive.open(member) as stream:
        magic, version, kind = unpack(stream, "<8sII")
        require(magic == b"<SALEAE>" and version in (1, 2, 3, 4) and kind == 100,
                f"Unsupported Saleae digital member version {version} or type {kind}")
        single, frequency, epoch, sub_ms = unpack(stream, "<Bdqd")
        require(single == 1 and math.isfinite(frequency) and frequency.is_integer() and frequency > 0,
                "Unsupported Saleae sample clock")
        require(math.isfinite(sub_ms) and 0 <= sub_ms < 1, "Invalid Saleae fractional timestamp")
        rate = int(frequency)
        bounds = []
        for _ in range(2):
            present, = unpack(stream, "<B")
            require(present in (0, 1), "Invalid optional Saleae capture bound")
            bounds.append(unpack(stream, "<Q")[0] if present else None)
        first, stop = bounds
        if stop is not None and version < 4:
            stop += 1  # Earlier layouts store the last included sample. Native v4 writes the exclusive bound.
        count, = unpack(stream, "<Q")
        require(0 < count <= member.file_size // 26, "Invalid Saleae digital block count")
        edges = array("Q")
        initial = last_level = last_stop = None
        for _ in range(count):
            lo, hi, level, data, anchors = block(stream, version, rate, member.file_size)
            require(last_stop is None or lo == last_stop, "Gapped or overlapping Saleae digital blocks")
            if last_stop is None:
                first = lo if first is None else first
                require(lo <= first, "Saleae trim starts before the first physical block")
            anchor = next(anchors, None)
            tick = lo
            for offset, duration in runs(data):
                if anchor is not None and offset >= anchor[1]:
                    require(anchor == (tick - lo, offset, level), "Inconsistent Saleae digital lookup entry")
                    anchor = next(anchors, None)
                end = tick + duration
                if end > first and (stop is None or tick < stop):
                    if initial is None:
                        initial = level
                    elif last_level != level:
                        edges.append(tick - first)
                    last_level = level
                tick = end
                level ^= 1
            require(tick == hi and anchor is None, "Saleae runs disagree with their block extent or lookup table")
            last_stop = hi
        stop = last_stop if stop is None else stop
        require(first < stop <= last_stop and initial is not None, "Saleae trim outside the stored waveform")
        require(stream.read(1) == b"", "Unexpected trailing Saleae channel data")
        return DigitalLane(rate, epoch + Fraction(str(sub_ms)), first, stop, initial, edges)


def fraction_string(value):
    return str(value.numerator) if value.denominator == 1 else str(value)


def names_for(meta, pins):
    if meta["version"] == 5:
        rows = ((r["type"], r["index"], r["name"]) for r in meta["session"]["channelSettings"])
    else:
        rows = ((r["channel"]["type"], r["channel"]["deviceChannel"], r["name"]) for r in meta["data"]["rowsSettings"]
                if r.get("type") == "channel" and r["channel"].get("category") == "legacy")
    result = {}
    for family, pin, name in rows:
        if family == "Digital" and pin in pins:
            require(type(pin) is int and isinstance(name, str) and pin not in result, "Ambiguous recorded Saleae channel label")
            result[pin] = name
    require(set(result) == pins, "A recorded Saleae input has no physical channel label")
    return result


def trigger_tick(value, rate):
    # Logic serializes a trigger as binary64 seconds, sometimes one ULP away from its hardware tick.
    if value is None or value == -1:
        return None
    require(isinstance(value, (float, int)) and math.isfinite(value), "Invalid Saleae digital trigger")
    sample = Fraction(str(value)) * rate
    nearest = round(sample)
    tolerance = Fraction.from_float(math.ulp(float(value))) * rate * 2
    return Fraction(nearest) if abs(sample - nearest) <= tolerance else sample


@dataclass
class SaleaeCapture:
    path: Path
    names: dict
    lanes: dict
    rate: int
    first: int
    stop: int
    epoch_ms: Fraction
    trigger: Fraction | None  # Trigger in ticks relative to the start of the stored interval.
    reference: dict | None
    analog_pins: list

    @classmethod
    def read(cls, path, archive, digital_only=False):
        members = entries(archive)
        require(members["meta.json"].file_size <= 64 * 1024**2, "Saleae metadata is too large")
        meta = json.loads(archive.read("meta.json"))
        require(isinstance(meta, dict) and isinstance(meta.get("binData"), list), "Invalid Saleae channel manifest")
        declared, analog = {}, {}
        for row in meta["binData"]:
            require(isinstance(row, dict), "Invalid Saleae manifest entry")
            kind = row.get("type")
            require(kind in ("Analog", "Digital") and row.get("category", "legacy") == "legacy",
                    "Unsupported Saleae instrument channel")
            table = declared if kind == "Digital" else analog
            pin = row.get("deviceChannel", row.get("index"))
            require(type(pin) is int and pin >= 0 and pin not in table, "Ambiguous physical Saleae channel")
            member = f"{kind.lower()}-{pin}.bin"
            require(row["file"] in (member, "./" + member), "Unexpected Saleae waveform member name")
            table[pin] = member
        waveform_members = {name for name in members if re.fullmatch(r"(?:digital|analog)-.+\.bin", name)}
        require(set(declared.values()) | set(analog.values()) == waveform_members, "Saleae manifest and recorded waveforms disagree")
        require(declared, "The Saleae recording has no digital channels")
        require(digital_only or not analog, "Mixed analog/digital Saleae capture. Use --digital-only to compare its digital inputs.")
        names = names_for(meta, set(declared))
        lanes = {pin: read_lane(archive, members[name]) for pin, name in declared.items()}
        axes = {(v.rate, v.first, v.stop, v.epoch_ms) for v in lanes.values()}
        require(len(axes) == 1, "Saleae digital channels have different clocks or stored intervals")
        rate, first, stop, epoch = axes.pop()
        state = meta["session"] if meta["version"] == 5 else meta["data"]
        times = meta["rapidDataStore"] if meta["version"] == 5 else state
        if times.get("captureStartTime") is not None:
            stamp = times["captureStartTime"]
            require(Fraction(stamp["unixTimeMilliseconds"]) + Fraction(str(stamp["fractionalMilliseconds"])) == epoch,
                    "Saleae metadata and channel capture origins disagree")
        metadata_rate = state.get("legacySettings", {}).get("sampleRate", {}).get("digital")
        require(metadata_rate is None or metadata_rate == rate, "Saleae metadata and channel sample rates disagree")
        trigger = trigger_tick(state.get("digitalTriggerTime"), rate)
        reference = state.get("timeManager", {}).get("t0", {"type": "startOfCapture"})
        return cls(path, names, lanes, rate, first, stop, epoch, None if trigger is None else trigger - first, reference, sorted(analog))

    @property
    def stored(self):
        return self.stop - self.first

    def time_origins(self):
        # Coordinate t(i) = (i - origin) / rate, for a local stored index i.
        reference = self.reference.get("type") if isinstance(self.reference, dict) else None
        export_origin = {"startOfCapture": -self.first, "trigger": self.trigger}.get(reference)
        return {"elapsed_from_first_stored_sample": 0, "relative_to_trigger": self.trigger,
                "relative_to_acquisition_start": -self.first,
                "absolute_utc": -self.first - self.epoch_ms * self.rate / 1000, "logic_export_time": export_origin}

    def summary(self):
        local_trigger = self.trigger
        return {"file": str(self.path), "channels": [{"pin": p, "name": self.names[p]} for p in sorted(self.names)],
                "sample_rate_hz": self.rate, "stored_samples": self.stored, "first_acquisition_sample": self.first,
                "stop_acquisition_sample": self.stop, "capture_start_unix_ns": fraction_string(self.epoch_ms * 1_000_000),
                "trigger_sample": None if local_trigger is None else
                (int(local_trigger) if local_trigger.denominator == 1 else str(local_trigger)),
                "display_time_reference": self.reference}
