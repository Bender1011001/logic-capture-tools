"""Generate the two-channel 4,096-sample recording used in the DSView save example."""
import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

COUNT = 4096
LABELS = ("Clock", "Data")


def generate(path):
    header = [
        "[version]", "version = 3", "[header]", "driver = DSLogic", "device mode = 0",
        "capturefile = data", f"total samples = {COUNT}", "total probes = 2",
        "total blocks = 1", "samplerate = 1 MHz", "trigger time = 1700000000123",
        "trigger pos = 1234", "probe0 = Clock", "probe1 = Data",
    ]
    session = {
        "Version": 3, "Device": "DSLogic", "DeviceMode": 0,
        "Sample count": str(COUNT), "Sample rate": "1000000",
        "channel": [
            {"index": index, "name": name, "type": 10000, "enabled": True,
             "colour": "default", "strigger": 0}
            for index, name in enumerate(LABELS)
        ],
        "decoder": [],
    }
    members = {"header": ("\n".join(header) + "\n").encode(),
               "session": json.dumps(session, indent=2).encode(), "decoders": b"[]"}
    for pin, period in enumerate((16, 113)):
        packed = bytearray(COUNT // 8)
        for sample in range(COUNT):
            if (sample // period) % 2:
                packed[sample // 8] |= 1 << (sample % 8)
        members[f"L-{pin}/0"] = bytes(packed)
    with ZipFile(path, "x") as archive:
        for name, data in members.items():
            entry = ZipInfo(name, (2023, 11, 14, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=9)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_file", type=Path)
    generate(parser.parse_args().new_file)
