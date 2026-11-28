# Learn an SPI pin layout from known words

The Viltrox camera remote recordings have four digital inputs. Suppose you know the bus uses SPI and have a few values observed on it. The following commands learn to read data returning from the device (MISO) using only physical input numbers, transitions and those known values.

Download `good_python.sal`, `buggy_rust.sal` and `good_rust.sal` from the pinned source and place them alongside the release's `recording-compare.pyz`. Only `good_python.sal` supplies training labels. [Original recordings](https://github.com/Awfa/ViltroxRemote/tree/c1df5c940e62ea50ad2bf9ce49fd2d2a580856b3)

```console
python recording-compare.pyz --spi fit good_python.sal --example 0 5936 "0 0 0 0 0 0 0 0" > miso-initial.json
python recording-compare.pyz --spi probe miso-initial.json good_python.sal
python recording-compare.pyz --spi refine miso-initial.json good_python.sal 210 1 > miso.json
python recording-compare.pyz --spi predict miso.json buggy_rust.sal > decoded.json
python recording-compare.pyz --spi predict miso.json good_rust.sal > decoded-good.json
```

The first eight return words are zero. Eight different rules explain them. The probe selects word index 210 (the 211th transfer), where the rules predict five different values. Logic 2 shows `0x1` in its MISO column. That single observation leaves one rule. Sample D3 on the rising edge of D1, four bits per word, most significant bit first, with normal polarity.

For the outgoing data (MOSI), the same eight transfers contain enough variation to identify D2 and the rest of the rule immediately.

```console
python recording-compare.pyz --spi fit good_python.sal --example 0 5936 "0 0 0 6 5 7 5 a" > mosi.json
python recording-compare.pyz --spi predict mosi.json buggy_rust.sal
```

The two learned models are also included here. You can pass either JSON file directly to `--spi predict` on another aligned recording with the same wiring. [Outgoing data model](viltrox-mosi.json) · [Return data model](viltrox-miso.json)

## Check against the original application

Open an original recording in Saleae Logic 2 and export its analyzer data table as CSV using the binary or hexadecimal display radix. Logic wrote binary values such as `0b00001010` in the reference export. For `buggy_rust.sal`, save the table as `buggy_rust.csv` alongside the `decoded.json` output above. The following Python snippet compares every returned word in order, including the word count.

```python
import csv
import json
from pathlib import Path

with open("buggy_rust.csv", newline="", encoding="utf-8-sig") as stream:
    expected = [int(row["miso"], 0) for row in csv.DictReader(stream)
                if row["name"] == "SPI" and row["type"] == "result"]
decoded = json.loads(Path("decoded.json").read_bytes())
assert decoded["words"] == expected
print(f"{len(expected)} return words matched")
```

The independent reference was Saleae Logic 2.4.50. With the initial eight transfers the tool called 768 of 800 values correctly and left 32 undecided. After checking word 210 on the teaching recording, the same two test recordings gave the results below. Always predicting zero would have matched 513 of the 800 values. The return wire carried nine nonzero words.

| Separate test recording | Outgoing words matched | Return words matched |
|---|---:|---:|
| `buggy_rust.sal` | 196 / 196 | 196 / 196 |
| `good_rust.sal` | 204 / 204 | 204 / 204 |

## Use another capture

Supply a digital DSView or Saleae capture with an SPI clock, one data direction and an aligned interval of complete words. `--example START STOP "WORDS"` uses local sample indices starting at zero, includes START, excludes STOP, and takes space-separated hexadecimal values. You can repeat it to teach multiple windows. `predict`, `probe` and `refine` accept `--start` and `--stop`. The word index for a probe or refinement is relative to that interval.

The learner tests word widths from 1 to 32 bits. The word-only model groups clock edges from the start of the selected interval, so choose a window with known word alignment and only the intended clock activity. An interval can have a whole number of words and still start at the wrong bit. For a capture with a chip-select pin, use `--spi fit-framing` to discover its polarity and restart the decoder at each selection. The longer remote recording that the word-only model refused is the worked framing example. [Learn and verify message boundaries](framing/README.md)

Each predicted word is an integer, or `null` if the remaining rules disagree. The command exits 2 on ambiguity or a decoding error. Models are ordinary JSON and contain every surviving rule.
