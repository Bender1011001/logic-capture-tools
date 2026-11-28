# Logic capture tools

Compare saved recordings by physical input, learn how to read an SPI bus, rename a Saleae channel or recover the recorded timing of a DSView save.

| Recording | Tools |
| --- | --- |
| Saleae Logic 2 `.sal` | [Compare digital signals and timing](#compare-your-own-recordings), [rename the first recorded digital input](#rename-a-logic-2-input) or [learn how to read an SPI recording](#learn-how-to-read-an-spi-recording) |
| Saleae Logic 1 `.logicdata` | [Preview and rename the first digital input](#rename-a-legacy-logic-input) |
| DSView `.dsl` | [Compare digital signals and timing](#compare-your-own-recordings) or [rename an input and repair a native save](#repair-a-dsview-save) |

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

## Learn how to read an SPI recording

If you know a few values sent on a digital bus that uses SPI, the `--spi fit` command can learn which pins carry clock and data, which clock edge to sample, how many bits form a word, and how to read those bits. Save the learned rules and use `--spi predict` on other recordings with the same wiring. Where the rules disagree, `--spi probe` suggests a word worth checking.

The worked example learns from eight transfers and one additional return value in a camera-remote recording. It then decodes all 400 transfers in two separate recordings in both directions. The release includes the standalone command and the trained models. [Commands, original recordings and native-export check](examples/spi/README.md)

For recordings with a chip-select wire, `--spi fit-framing` can also learn when each message begins and ends. On one longer capture from the same camera-remote project, the framed decoder matched 1,361 select assertions, 1,361 deassertions and 2,334 four-bit words in each direction against the Saleae Logic export. Every return word was zero, so the return bit order remains unresolved. [Framing example, trained models and row-by-row check](examples/spi/framing/README.md)

## Rename a Logic 2 input

The Logic 2 editor reads the name of the lowest-numbered recorded digital input and writes a renamed copy. The recipe was verified in Logic 2.4.50. With Python 3.11 or later, run this example from `labels/` in the full release bundle or from the folder containing the standalone download. [Logic 2 editor ZIP](https://github.com/Bender1011001/logic-capture-tools/releases/latest/download/recording-label-tool.zip)

```console
python -m zipfile -e recording-label-tool.zip logic2-label
cd logic2-label
python archive_example/recording_edit.py inspect recipes/first-recorded-digital.json demo/small_spi.sal
python archive_example/recording_edit.py rename recipes/first-recorded-digital.json demo/small_spi.sal --new "SPI clock" --output edited
```

The included SPI demo starts at D3. Inspection returns `Channel 3` and the rename writes `edited/small_spi.sal`. For a folder, pass its path in place of the demo and add `--pattern "*.sal"`. When analog and digital rows share the same physical connector, their linked labels change together. The kit includes the recipe, a training guide and source notices for the recordings.

## Rename a legacy Logic input

Use Python 3.10 or later with a compatible `.logicdata` recording. Start in `labels/` in the full release bundle or in the folder containing the standalone download. Substitute your recording's path for `input.logicdata`. The preview reports the current first and second names. [Logic 1 editor ZIP](https://github.com/Bender1011001/logic-capture-tools/releases/latest/download/legacy-logic-label.zip)

```console
python -m zipfile -e legacy-logic-label.zip logic1-label
python logic1-label/portable.py preview input.logicdata "Bus clock"
python logic1-label/portable.py edit input.logicdata "Bus clock" edited.logicdata
```

The editor requires at least two recognizable label records and accepts printable ASCII names of 1–255 bytes. It creates a new file and reports both file hashes. For an independent check of the selected channel, add `--native-header original.csv` using a sample-number CSV exported from the original in Logic 1.2.40. The command requires all predicted names to match the exported header.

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

The suite exercises block boundaries, exact sample times, missing inputs, corrupt files, both native DSView saves, the Saleae export comparison, SPI word and message framing, and both packaged label commands. Install 7-Zip to include the DSView write tests.

The tools use the repository's MIT license. The gyroscope comparison example carries Saleae's original MIT notice. Inside the Logic 2 editor ZIP, `SOURCES.md` identifies the Apache-2.0 SPI demo and the two MIT-licensed sources used for training, with their notices in `licenses/`. [Tool license](LICENSE) · [Gyroscope notice](examples/saleae/LICENSE.txt)
