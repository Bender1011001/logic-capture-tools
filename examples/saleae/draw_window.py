"""Draw a sample-aligned timing diagram from the bundled Logic 2 CSV exports."""

import argparse
import csv
from fractions import Fraction
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
RATE = 50_000_000
ORIGIN = 16_750_419
OFFSETS = range(-2, 8)


def read_window(filename):
    changes = {}
    with (HERE / filename).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source)
        next(reader)
        for time, *values in reader:
            tick = Fraction(time) * RATE
            if tick.denominator != 1:
                raise ValueError(f"{filename}: timestamp {time} is off the sample grid")
            changes[int(tick)] = tuple(map(int, values))
    return [changes[max(t for t in changes if t <= ORIGIN + offset)] for offset in OFFSETS]


def render():
    before = read_window("gyro-native-relative.csv")
    after = read_window("gyro-edge-relative.csv")
    counts = [sum(x != y for x, y in zip(a, b, strict=True)) for a, b in zip(before, after, strict=True)]
    ns = 1_000_000_000 // RATE
    width = 66
    start = 184
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 880 370" role="img" aria-labelledby="title detail">',
        '<title id="title">Two edits overlap for one sample</title>',
        f'<desc id="detail">Digital levels from the original and edited Logic 2 exports. '
        f'Changed channel counts by {ns} ns sample: {counts}.</desc>',
        '<style>text{font:15px system-ui,sans-serif;fill:#243d50}.em{font-weight:650}'
        '.axis{font:14px monospace}.title{font:bold 21px system-ui,sans-serif}</style>',
        '<rect width="880" height="370" rx="12" fill="#f5f8fa"/>',
        '<text x="25" y="35" class="title">Gyroscope capture</text>',
        f'<text x="850" y="34" text-anchor="end">50 MHz  ·  {ns} ns per sample</text>',
    ]
    for i, offset in enumerate(OFFSETS):
        x = start + width * i
        if counts[i]:
            fill = "#ffcf8e" if counts[i] > 1 else "#fcead3"
            svg.append(f'<rect x="{x}" y="57" width="{width}" height="241" fill="{fill}"/>')
        svg.append(f'<path d="M{x} 57V298" stroke="#cdd7de"/>')
        svg.append(f'<text x="{x}" y="322" text-anchor="middle" class="axis">{offset * ns}</text>')
        svg.append(f'<text x="{x + width // 2}" y="284" text-anchor="middle" class="em">{counts[i]}</text>')
    svg.append(f'<path d="M{start + len(OFFSETS) * width} 57V298" stroke="#cdd7de"/>')

    for lane, (channel, label, data, color) in enumerate([
        (0, "Original", before, "#465e79"), (0, "Edited", after, "#00796f"),
        (2, "Original", before, "#465e79"), (2, "Edited", after, "#00796f"),
    ]):
        y = 92 + 45 * lane + (14 if lane >= 2 else 0)
        levels = [y - 25 * sample[channel] for sample in data]
        parts = [f"M{start} {levels[0]}"]
        for i, level in enumerate(levels):
            parts.append(f"V{level}h{width}")
        svg.extend([
            f'<text x="25" y="{y - 7}" class="em">D{channel}</text>',
            f'<text x="65" y="{y - 7}">{label}</text>',
            f'<path d="{"".join(parts)}" stroke="{color}" stroke-width="3.5" fill="none"/>',
        ])
    svg.extend([
        '<text x="25" y="284" class="em">Changed values</text>',
        '<text x="25" y="322">Time (ns)</text>',
        f'<text x="{start}" y="351">Time zero is sample {ORIGIN:,}. Shading marks intervals with a changed value.</text>',
        '</svg>',
    ])
    return "\n".join(svg) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare the checked-in SVG with both exports")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    path = HERE / "edge-window.svg"
    expected = render()
    matches = path.exists() and path.read_text(encoding="utf-8") == expected
    if not args.check and not matches:
        path.write_text(expected, encoding="utf-8", newline="\n")
    ok = matches or not args.check
    message = "Diagram matches both CSV exports" if ok else "Run python examples/saleae/draw_window.py to refresh the diagram"
    print(json.dumps({"ok": ok, "message": message}) if args.json else message)
    raise SystemExit(0 if ok else 1)
