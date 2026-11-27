# Gyroscope recording

Saleae published the L3G4200D recording under the MIT license. `gyro-native.sal` is a Logic 2 Save As of the original. `gyro-edge.sal` is a controlled edit of that saved file. The two CSV files are digital relative-time exports from Logic 2.4.50 for Windows. The source capture, channel identities and waveform remain attributable to the original project. [Source capture at the tested revision](https://github.com/saleae/extension-gyro-L3G4200D/blob/9ec69844add70d35c20c95745a572571bc1bc821/files/i2c_gyro_2.2.5.sal) · [Original license](LICENSE.txt)

| Pin | Label in edited file | Controlled signal edit |
|---|---|---|
| D0 | `Gyro data` | The falling edge moved from sample 16,750,419 to 16,750,422 |
| D2 | `Pulse witness` | A high pulse spans samples 16,750,421 through 16,750,423 inclusive |

At 50 MHz the D0 edge moved from 0.335008380 s to 0.335008440 s. Look up those times in the CSV exports, or run the test suite to compare the levels across the full acquisition. [Export comparison test](../../tests/test_examples.py)
