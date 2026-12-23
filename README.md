# Logic capture tools

Find the first edge that moved between two recordings. Compare Saleae or DSView captures by physical input, see exactly which samples changed, and check whether an edit also changed the acquisition timing.

## Try it on a hardware capture

A gyroscope recording was saved in Saleae Logic 2 and edited in two places. The falling edge on D0 moved **60 ns**. A new pulse on D2 lasted **60 ns**. The edits overlap for one 20 ns sample.

[![Digital timing diagram. D0 differs for the first three samples and D2 for the last three. Both differ at 40 ns.](examples/saleae/edge-window.svg)](examples/saleae/README.md)

Run this from the repository root or the extracted [release bundle](https://github.com/Bender1011001/logic-capture-tools/releases/latest) with Python 3.11 or later. The comparator uses the standard library.

```sh
python recording-compare.pyz examples/saleae/gyro-native.sal examples/saleae/gyro-edge.sal
```

Expected output includes this line. The command exits **1** because it found a difference.

```text
6 changed channel values at 5 distinct sample instants over 274,071,552 shared indices on 4 common channels.
```

The counts come from the two `.sal` files. The diagram comes from separate [Logic 2.4.50 CSV exports](examples/saleae/). The [example tests](tests/test_examples.py) check that the levels in those exports agree with the comparator.

## Choose a tool

| Recording | Tools |
| --- | --- |
| Saleae Logic 2 `.sal` | [Compare digital signals and timing](#compare-your-own-recordings), [rename the first recorded digital input](GUIDE.md#rename-a-logic-2-input) or [learn how to read an SPI recording](GUIDE.md#learn-how-to-read-an-spi-recording) |
| Saleae Logic 1 `.logicdata` | [Preview and rename the first digital input](GUIDE.md#rename-a-legacy-logic-input) |
| DSView `.dsl` | [Compare digital signals and timing](#compare-your-own-recordings) or [rename an input and repair a native save](GUIDE.md#repair-a-dsview-save) |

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

## A timing bug in DSView

A channel rename in DSView 1.3.2 could shift the trigger and recorded time even when the digital samples stayed identical. The [original, native save and corrected save](examples/dsview/) make that distinction visible. [Repair walkthrough](GUIDE.md#repair-a-dsview-save) · [Upstream proposal](https://github.com/DreamSourceLab/DSView/pull/925)

## Run the checks

```console
python -m unittest discover -s tests -v
python examples/saleae/draw_window.py --check
python build.py --output rebuilt.pyz
```

Install 7-Zip to include the DSView write tests. The build command creates a separate comparator from the source tree.

The tools use the repository's MIT license. The gyroscope comparison example carries Saleae's original MIT notice. Inside the Logic 2 editor ZIP, `SOURCES.md` identifies the Apache-2.0 SPI demo and the two MIT-licensed sources used for training, with their notices in `licenses/`. [Tool license](LICENSE) · [Gyroscope notice](examples/saleae/LICENSE.txt)
