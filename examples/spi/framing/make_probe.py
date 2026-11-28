"""Recreate the seven-sample chip-select edit on the pinned Viltrox teaching capture."""
import argparse
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


SOURCE = "e65bce2517ec806693d94970eb411ee9af0dc7e2ff06c95887719f87d0ecd6a3"
EDITED_LANE = "1ced09fb7bc6c2fa353465232927e0866b75f06203f68ad4f170f4f4c6428b8d"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if sha256(args.source.read_bytes()).hexdigest() != SOURCE:
        parser.error("Expected the pinned powr_and_channel_switch.sal recording")
    with ZipFile(args.source) as original:
        channel = bytearray(original.read("digital-2.bin"))
        # Shorten the asserted run and extend the next run by the same seven samples.
        channel[130:132] = bytes((91, 21))
        if sha256(channel).hexdigest() != EDITED_LANE:
            raise ValueError("Unexpected teaching waveform")
        with ZipFile(args.output, "x", compression=ZIP_DEFLATED) as out:
            for name in original.namelist():
                out.writestr(name, channel if name == "digital-2.bin" else original.read(name))


if __name__ == "__main__":
    main()
