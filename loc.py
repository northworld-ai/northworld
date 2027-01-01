#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Count the lines of Northworld and its parts, per area: code and config, tests, docs, boilerplate.

    ./loc.py                       this repository, with rookery/ and wuji/ as rows of their own when they are here
    ./loc.py rookery=../AgentHostRookery wuji=../wuji
                                   also those checkouts, each a row named before its `=`
    ./loc.py --files [...]         every file, with its area and lines, instead of the table

Only files git tracks are counted (so no .venv, no .env). A binary file (fonts, images, PDFs) has no lines: the
table gives how many there are and their size. The areas, by path:
  * boilerplate: licence texts and ignore files (LICENSE, OFL.txt, .gitignore, .dockerignore, .gitattributes);
  * tests: anything in a tests/ folder (golden files too), test_*.py, *_test.py and test.sh;
  * docs: *.md, and anything in a docs/ folder;
  * code and config: everything else.
"""
import subprocess
import sys
from pathlib import Path, PurePosixPath

AREAS = ("code and config", "tests", "docs", "boilerplate")
BOILERPLATE = {"LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING", "OFL.txt", ".gitignore", ".dockerignore",
               ".gitattributes"}


def area(rel: str) -> str:
    p = PurePosixPath(rel)
    if p.name in BOILERPLATE:
        return "boilerplate"
    if "tests" in p.parts[:-1] or p.name == "test.sh" or (p.suffix == ".py" and (p.name.startswith("test_")
                                                                                 or p.stem.endswith("_test"))):
        return "tests"
    if p.suffix == ".md" or "docs" in p.parts[:-1]:
        return "docs"
    return "code and config"


def lines(data: bytes) -> int | None:
    """Its lines as `wc -l` counts them, plus a last one without a newline; None for a binary file."""
    if b"\0" in data:
        return None
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def tracked(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
    return sorted(f for f in out.decode().split("\0") if f and (root / f).is_file())


def count(name: str, root: Path, skip: list[Path]) -> dict:
    """One row: lines per area, binary files and their bytes, and each file. Files under `skip` are another row's."""
    row = {"name": name, **{a: 0 for a in AREAS}, "binary": 0, "binary_bytes": 0, "files": []}
    for rel in tracked(root):
        path = (root / rel).resolve()
        if any(path.is_relative_to(s) for s in skip):
            continue
        data = path.read_bytes()
        n, a = lines(data), area(rel)
        row["files"].append((rel, a, n, len(data)))
        if n is None:
            row["binary"] += 1
            row["binary_bytes"] += len(data)
        else:
            row[a] += n
    return row


def table(rows: list[dict]) -> str:
    total = {"name": "total", **{k: sum(r[k] for r in rows) for k in (*AREAS, "binary", "binary_bytes")}}
    head = ["", *AREAS, "total", "binary files"]
    body = [[r["name"], *(f"{r[a]:,}" for a in AREAS), f"{sum(r[a] for a in AREAS):,}",
             f"{r['binary']} ({r['binary_bytes'] / 1024:,.0f} KB)"] for r in (*rows, total)]
    width = [max(len(x[i]) for x in [head, *body]) for i in range(len(head))]
    fmt = lambda cells: "  ".join(c.ljust(w) if i == 0 else c.rjust(w)  # noqa: E731
                                  for i, (c, w) in enumerate(zip(cells, width))).rstrip()
    out = [fmt(head), *map(fmt, body[:-1]), "  ".join("-" * w for w in width), fmt(body[-1])]
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    files = "--files" in argv
    args = [a for a in argv if a != "--files"]
    here = Path(__file__).resolve().parent
    roots = [("northworld", here)] + [(n, here / n) for n in ("rookery", "wuji") if (here / n).is_dir()]
    for a in args:
        name, _, path = a.rpartition("=")
        p = Path(path).resolve()
        if not (p / ".git").exists():
            print(f"loc: {path} is not a git checkout", file=sys.stderr)
            return 2
        roots = [r for r in roots if r[0] != (name or p.name)] + [(name or p.name, p)]
    rows = [count(n, p, [q for m, q in roots if q != p and q.is_relative_to(p)]) for n, p in roots]
    if files:
        for r in rows:
            for rel, a, n, size in r["files"]:
                print(f"{r['name']}\t{a}\t{'binary' if n is None else n}\t{size}\t{rel}")
        return 0
    sys.stdout.write(table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
