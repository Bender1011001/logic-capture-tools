# Logic capture tools

Compare two saved logic-analyzer recordings by physical input. The command reports which channels were renamed, which samples changed, and which edges moved in time. It reads DSView `.dsl` and Saleae Logic 2 `.sal` files directly. A separate editor can recover the recorded timing of a DSView save if you still have its original.

## Try it on a hardware capture

Download and extract the release bundle, or clone this repository. Run the following from the extracted directory with Python 3.11 or later. The comparison uses the Python standard library. [Download the release](https://github.com/Bender1011001/logic-capture-tools/releases/latest)

```console
python recording-compare.pyz examples/saleae/gyro-native.sal examples/saleae/gyro-edge.sal
```

The first file is a gyroscope recording saved in Logic 2. The second has two deliberate edits to the signal. D0's falling edge moved three samples (60 ns), and D2 gained a three-sample pulse. The changes overlap for one sample. Across 274,071,552 shared sample instants, the result is **six changed channel values at five distinct instants**. Both renamed channels appear in the report. The example includes both relative-time CSV exports from Logic 2.4.50 and a test that compares their rows with the tool's output. [Recording and attribution](examples/saleae/README.md)

## Compare your own recordings

```console
python recording-compare.pyz before.dsl after.dsl
python recording-compare.pyz before.sal after.sal --json > changes.json
```

Use two files from the same format. The default report counts every change and shows up to eight changed intervals and eight affected edge indices per channel. Use `--limit 0` for counts or `--all` for every interval and edge. An interval `[start, stop)` includes its start and excludes its stop.

| Exit code | Meaning |
|---|---|
| 0 | Recorded digital names, samples and acquisition timing match within the comparison scope |
| 1 | The tool found a difference |
| 2 | The comparison could not be completed |

The reader handles digital DSView v2/v3 recordings with numbered waveform blocks and Logic 2 archives with legacy-device digital channels. For a mixed Saleae capture, add `--digital-only` to select its digital inputs. Sample index zero is the first stored sample in each input. Unmatched pins and intervals are reported separately. Trigger-relative and absolute times depend on the timing information stored in the recording. Decoder settings, analog samples and display settings fall outside the comparator's verdict.

## Repair a DSView save

DSView 1.3.2 can reset the trigger position and rewrite the recorded time when you rename a channel and save the entire capture. This example starts with a generated 1 MHz trace and the actual file written by stock DSView's Save dialog. Both are under 2 KB. [Bug report](https://github.com/DreamSourceLab/DSView/issues/924) · [Upstream fix](https://github.com/DreamSourceLab/DSView/pull/925) · [Before and after](examples/dsview/README.md)

```console
python recording-compare.pyz examples/dsview/generated.dsl examples/dsview/stock-save.dsl
python instrument_transfer/dsl_editor.py restore-timing examples/dsview/generated.dsl examples/dsview/stock-save.dsl "Clock input" repaired.dsl
python recording-compare.pyz repaired.dsl examples/dsview/fixed-save.dsl
```

The first command reports the channel rename and timing changes, with zero changed signal samples. The editor writes a new file using the source timing, checks both channel-name copies, verifies the stored waveform members and checks the decoder configuration. The last comparison exits 0. The writes require `7z` or `7zz` on PATH and a new output path.

For a batch rename, the first command below gives the first stored physical input the requested name in each supported recording. The second pairs a folder of already-renamed native saves to originals by waveform and recording metadata. It writes verified repairs and records ambiguous or unmatched inputs in `repair-report.json`. Use separate input directories and a new output directory.

```console
python instrument_transfer/dsl_batch.py originals "Clock input" renamed
python instrument_transfer/pair_repairs.py originals native-saves "Clock input" repaired-captures
```

## Run the checks

```console
python build.py
python -m unittest discover -s tests -v
```

The suite exercises block boundaries, exact sample times, missing inputs, corrupt files, both native DSView saves and the Saleae export comparison. Install 7-Zip to include the repair write test. The standalone tools use the [MIT license](LICENSE). The Saleae example carries its [original MIT notice](examples/saleae/LICENSE.txt).
