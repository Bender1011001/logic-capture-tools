"""Build the dependency-free recording-compare.pyz command from the checked-in sources."""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
MODULES = (
    "instrument_transfer/recording_compare.py", "instrument_transfer/ds_fields.py",
    "instrument_transfer/saleae_capture.py", "instrument_transfer/spi_inference.py", "instrument_transfer/spi_framing.py",
    "instrument_transfer/packed_witness.py", "archive_example/archive_edit.py",
    "archive_example/fast_archive.py", "archive_example/json_field.py",
    "archive_example/relational.py", "by_example/field_edit.py",
)
ENTRY = (
    b"from pathlib import Path\nimport sys\n"
    b"sys.path.insert(0, str(Path(__file__).parent / 'instrument_transfer'))\n"
    b"from recording_compare import main\nraise SystemExit(main())\n"
)


def application():
    files = {name: (ROOT / name).read_bytes() for name in MODULES}
    files["__main__.py"] = ENTRY
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, data in sorted(files.items()):
            entry = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    return buffer.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "recording-compare.pyz")
    target = parser.parse_args().output
    data = application()
    target.write_bytes(data)
    print(sha256(data).hexdigest(), target.name)
