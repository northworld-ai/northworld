#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Copy the shared files into the Dreamers that use them, or check that the copies match.

A Dreamer's image is built from its own folder, so a shared file has to be inside each one. The source of
each is here, in dreamer-kit/. A Dreamer says which it wants by naming the file in its Dockerfile
(`COPY dreamlib.py ...`). Never edit a copy.

    python3 dreamer-kit/sync.py            copy
    python3 dreamer-kit/sync.py --check    fail if any copy differs or is missing
"""
import shutil
import sys
from pathlib import Path

SHARED = ("dreamlib.py", "harnesses.yaml")


def wants(folder: Path) -> list[str]:
    dockerfile = folder / "Dockerfile"
    text = dockerfile.read_text() if dockerfile.is_file() else ""
    return [name for name in SHARED if name in text]


def main(argv: list[str]) -> int:
    kit = Path(__file__).resolve().parent
    check = "--check" in argv
    bad = 0
    for folder in sorted(p for p in (kit.parent / "dreamers").iterdir() if p.is_dir()):
        for name in wants(folder):
            copy = folder / name
            if check:
                if not copy.is_file() or copy.read_bytes() != (kit / name).read_bytes():
                    print(f"{copy.relative_to(kit.parent)}: not the same as dreamer-kit/{name}", file=sys.stderr)
                    bad = 1
            else:
                shutil.copyfile(kit / name, copy)
                print(f"copied {name} to {folder.name}/")
    return bad


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
