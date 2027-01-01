#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Check the provider table (providers.toml), and list it.

  python3 -I providers/providers.py check [FILE [WUJI]]   validate; print each problem; exit 1 if any
  python3 -I providers/providers.py list [FILE]           one line per provider: name, harness, secret, held_by

`check` reads the table strictly (table.py's `load` and `problems`), and checks it
against wuji's configuration, WUJI (default wuji/wuji.toml): every wuji_connection
is a connection there, and each provider's secret is the key it reads. The loader
and the checks are table.py's; this is their command line.
"""
import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location("table", Path(__file__).with_name("table.py"))
T = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(T)


def main(argv: list) -> int:
    if not argv or argv[0] not in ("check", "list") or len(argv) > (3 if argv[0] == "check" else 2):
        print(__doc__.split("\n\n")[0], file=sys.stderr)
        return 2
    path = argv[1] if len(argv) >= 2 else T.DEFAULT_FILE
    try:
        table = T.load(path)
    except (T.TableError, OSError) as e:
        print(f"providers: {path}: {e}", file=sys.stderr)
        return 1
    found = T.problems(table)
    if argv[0] == "check" and not found:
        wuji = argv[2] if len(argv) == 3 else T.DEFAULT_WUJI
        try:
            found = T.wuji_problems(table, T.read_wuji(wuji), str(wuji))
        except T.TableError as e:
            found = [str(e)]
    for p in found:
        print(f"providers: {p}", file=sys.stderr)
    if found:
        return 1
    if argv[0] == "list":
        for name, p in T.providers(table).items():
            print(name, p["harness"], p["secret"], p["held_by"], sep="\t")
    else:
        print(f"ok: {len(T.providers(table))} providers, {len(T.harnesses(table))} harnesses")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
