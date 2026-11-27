# DSView full-save reproduction

`generated.dsl` is a synthetic digital recording with 4,096 sample instants at 1 MHz. It has two square waves, a trigger at sample 1,234, and a stored timestamp of 1,700,000,000,123 ms. Recreate the input with `python generate.py another.dsl`.

Open `generated.dsl`, rename the first channel from `Clock` to `Clock input`, click **Save**, and give the whole capture a new filename. Use the ordinary full save with no cursor range selected.

| File | Saved by | Trigger sample | Trigger time (epoch ms) |
|---|---|---:|---:|
| `generated.dsl` | Fixture generator | 1,234 | 1,700,000,000,123 |
| `stock-save.dsl` | Stock DSView 1.3.2, Ubuntu 22.04 | 0 | 1,795,818,316,324 |
| `fixed-save.dsl` | DSView built from the submitted commit | 1,234 | 1,700,000,000,123 |

Fresh stock DSView processes reopened all three files. The saves both showed `Clock input` and `Data`. Each CSV export had 290 rows including the initial state. The packed sample words and the transition indices matched across all three exports. The replacement time in the stock file varies each time you run the experiment. [Bug report](https://github.com/DreamSourceLab/DSView/issues/924) · [Tested change](https://github.com/DreamSourceLab/DSView/pull/925/commits/4e4b5ad67f493acdafaf122be7f48e84a25bb057)

The `.dsl` files are ZIP archives. Run `python trigger_fields.py` from this directory to read all three headers. The following snippet shows the same check with Python alone. The [native readback record](native-readback.json) contains the sample and transition hashes computed from each DSView export.

```python
from zipfile import ZipFile

for name in ("generated.dsl", "stock-save.dsl", "fixed-save.dsl"):
    with ZipFile(name) as archive:
        lines = archive.read("header").decode("utf-8").splitlines()
    print(name, [line for line in lines if line.startswith(("trigger pos =", "trigger time ="))])
```
