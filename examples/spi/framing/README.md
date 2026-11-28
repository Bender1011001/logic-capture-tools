# Learn where SPI messages start and end

This example learns from one Viltrox camera-remote recording and decodes a different, longer one. A message is the interval from a chip-select assertion to its deassertion. It can contain several words. The models here use the wiring of `powr_and_channel_switch.sal` and `saleae_capture.sal`. [Original teaching recording](https://github.com/Awfa/ViltroxRemote/blob/c1df5c940e62ea50ad2bf9ce49fd2d2a580856b3/powr_and_channel_switch.sal) · [Original longer recording](https://github.com/Awfa/ViltroxRemote/blob/c1df5c940e62ea50ad2bf9ce49fd2d2a580856b3/saleae_capture.sal)

## Decode the longer recording

Place `saleae_capture.sal` in the repository root and run these commands there. They use the two saved models included alongside this guide. [Outgoing model](remote-mosi.json) · [Return model](remote-miso.json)

```console
python recording-compare.pyz --spi predict examples/spi/framing/remote-mosi.json saleae_capture.sal > tx.json
python recording-compare.pyz --spi predict examples/spi/framing/remote-miso.json saleae_capture.sal > rx.json
```

To check the result, open the **original longer recording** in Saleae Logic 2. Export the full SPI analyzer data table to `native.csv`, including the enable, disable and result rows. Use binary or hexadecimal values and keep the recording's original time origin. This capture has a 10 MHz sample clock and its exported time zero is local sample zero.

```console
python examples/spi/framing/check_export.py tx.json rx.json native.csv --rate 10000000
```

The reference export from Logic 2.4.50 contained 5,056 rows. The earlier word-only trial had encountered this same recording and declined it because its clock edges did not form complete words. For the framing trial, the predictions were saved before opening it for a new native export. Every row matched in order.

| Checked against Logic | Matched |
|---|---:|
| Chip-select assertions | 1,361 / 1,361 |
| Chip-select deassertions | 1,361 / 1,361 |
| Words on the outgoing wire (MOSI) | 2,334 / 2,334 |
| Words on the return wire (MISO) | 2,334 / 2,334 |
| Words with the same start and end sample | 2,334 / 2,334 |

Of the 1,361 closed selections, 444 contained complete words, 833 had no clock edges inside, and 84 ended after one clock edge. The capture also started with select already active. The decoder marked that initial interval as clipped. The outgoing wire used all 16 four-bit values. Every return word was zero, so both return bit orders still fit.

Repeating training and prediction on copies containing only waveform members and anonymously named physical pins gave identical results. After scoring, we checked the saved Logic settings on both original recordings. Both assigned D2 to select, D3 to clock, D4 to outgoing data and D5 to return data, matching the learned pins.

## Reproduce the training

Place the original `powr_and_channel_switch.sal` beside the longer recording. The eight labelled words come from the short teaching recording only. The learner searches the other physical pins and both active levels for a select wire. On this clean trace it finds D2 active low and D3 idle low. Both rising- and falling-edge sampling explain the original teaching words.

```console
python recording-compare.pyz --spi fit powr_and_channel_switch.sal --example 0 224 "a 2 8 1 f 0 e 0" > tx-word.json
python recording-compare.pyz --spi fit powr_and_channel_switch.sal --example 0 224 "0 0 0 0 0 0 0 0" > rx-word.json
python recording-compare.pyz --spi fit-framing tx-word.json powr_and_channel_switch.sal > tx-initial.json
python recording-compare.pyz --spi fit-framing rx-word.json powr_and_channel_switch.sal > rx-initial.json
python examples/spi/framing/make_probe.py powr_and_channel_switch.sal teaching-probe.sal
```

The probe is a copy with one D2 transition moved from sample 463 to 456. The original file stays at its source path. Open the copy in Logic and count the SPI result rows between the assertion at local sample 364 and the deassertion at 456. The two hypotheses predict four words on the rising edge or three on the falling edge. Logic reports four. Supply that one observed count to train both directions.

```console
python recording-compare.pyz --spi fit-framing tx-initial.json teaching-probe.sal --message 364 456 4 > tx-framed.json
python recording-compare.pyz --spi fit-framing rx-initial.json teaching-probe.sal --message 364 456 4 > rx-framed.json
```

The resulting models can be used in the first two prediction commands above. The earlier word-only models reject this entire longer capture because its total number of sampling edges does not divide into four-bit words.

## Use your own recording

Automatic discovery assumes a clean teaching capture of a single selected device. At least two fully observed selections must carry words, and together the qualifying selections must account for every recorded clock edge. For a shared bus or a short teaching capture, supply `--message START STOP COUNT` using an observed assertion, deassertion and count of complete words. Repeat the option for more observations. These are local stored sample indices. You can also apply new observations to an existing framed model.

Predictions start fresh at each observed assertion. They leave clipped selections undecoded, identify a clock in the wrong idle state at assertion, and report remaining clock edges after the final complete word. At a simultaneous clock and select transition, the clock state at assertion sets the starting state. Sampling occurs strictly inside the selected interval. A word sampled on the leading edge can finish before the last trailing edge. If rules disagree on a value, the result is `null`. If their word timing differs within a selection, that selection is marked `ambiguous_timing`. If their chip-select boundaries differ, the tool reports the ambiguity and returns exit code 2. [Saleae SPI analyzer frame definitions](https://github.com/saleae/spi-analyzer#output-frame-format)
