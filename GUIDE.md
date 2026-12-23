# Reading and editing captures

[Back to the comparator](README.md) · Run commands from the repository root. Each editor writes a separate output file.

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

DSView 1.3.2 can reset the trigger position and rewrite the recorded time when you rename a channel and save the entire capture. This example starts with a generated 1 MHz trace and the actual file written by stock DSView's Save dialog. Both are under 2 KB. [Bug report](https://github.com/DreamSourceLab/DSView/issues/924) · [Proposed upstream fix](https://github.com/DreamSourceLab/DSView/pull/925) · [Before and after](examples/dsview/README.md)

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
