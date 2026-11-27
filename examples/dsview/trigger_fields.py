"""Print recorded trigger positions and times from the headers of DSView .dsl files."""
import argparse
from pathlib import Path
from zipfile import ZipFile


def fields(path):
    with ZipFile(path) as capture:
        lines = capture.read("header").decode("utf-8").splitlines()
    values = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip() in {"trigger pos", "trigger time"}:
            values[key.strip()] = value.strip()
    return values


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="*")
    directory = Path(__file__).resolve().parent
    examples = [directory / name for name in ("generated.dsl", "stock-save.dsl", "fixed-save.dsl")]
    for file in parser.parse_args().files or examples:
        values = fields(file)
        print(f"{file.name}: trigger pos = {values.get('trigger pos', 'missing')}, "
              f"trigger time = {values.get('trigger time', 'missing')}")
