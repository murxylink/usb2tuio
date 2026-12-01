#!/usr/bin/env python3
"""Build the portable Linux archive using the Python standard library."""

import argparse
import gzip
import io
from pathlib import Path
import re
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_FILES = (
    "__init__.py", "__main__.py", "main.py", "touch.py", "tuio.py",
    "web/index.html", "web/ui.css", "web/ui.js",
)


def zipapp():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        contents = [(
            "__main__.py",
            b"from usb2tuio.main import main\n\nif __name__ == '__main__':\n    main()\n",
        )]
        for name in RUNTIME_FILES:
            contents.append((f"usb2tuio/{name}", (ROOT / "usb2tuio" / name).read_bytes()))
        for name, data in contents:
            archive.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    return stream.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zipapp", type=Path, help="write only the runnable .pyz")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    if args.zipapp:
        args.zipapp.write_bytes(zipapp())
        return

    version = re.search(
        r'^__version__ = "([0-9.]+)"$',
        (ROOT / "usb2tuio/__init__.py").read_text(encoding="utf-8"),
        re.MULTILINE,
    ).group(1)
    prefix = f"usb2tuio-{version}"
    args.out_dir.mkdir(parents=True, exist_ok=True)
    destination = args.out_dir / f"{prefix}-linux.tar.gz"
    with destination.open("wb") as file, gzip.GzipFile(
        filename="", mode="wb", fileobj=file, mtime=0
    ) as compressed, tarfile.open(fileobj=compressed, mode="w") as archive:
        contents = [("usb2tuio.pyz", zipapp(), 0o644)]
        for name in ("README.md", "install.sh", "services/usb2tuio.service.in", "services/usb2tuio.openrc.in"):
            contents.append((name, (ROOT / name).read_bytes(), 0o755 if name == "install.sh" else 0o644))
        for name, data, mode in contents:
            entry = tarfile.TarInfo(f"{prefix}/{name}")
            entry.mode = mode
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    print(destination)


if __name__ == "__main__":
    main()
