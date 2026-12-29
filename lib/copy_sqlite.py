#!/usr/bin/env python3
"""Write a safe copy of a live SQLite database to standard output.

    copy_sqlite.py /srv/whatsapp-gateway/data/gateway.sqlite3 > copy.sqlite3

It uses SQLite's own online backup (what `.backup` does in the sqlite3
shell), so the copy is whole even while the WhatsApp gateway is writing. A
plain `cp` could catch half a change, or miss what is still in the `-wal`
file beside the database. The copy is checked before a single byte goes out.

backup.sh runs this as the gateway's user, not as root: SQLite may create
`-wal` and `-shm` files next to the database, and one owned by root would
lock the gateway out. Standard library only.
"""

import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path


def copy_database(source: Path, copy: Path) -> None:
    # mode=rw: fail if the database is not there, instead of creating one.
    live = sqlite3.connect(f"{source.resolve().as_uri()}?mode=rw", uri=True)
    target = sqlite3.connect(copy)
    try:
        live.backup(target)
        # One self-contained file that needs no -wal beside it.
        target.execute("PRAGMA journal_mode=DELETE")
        verdict = target.execute("PRAGMA integrity_check").fetchone()[0]
        if verdict != "ok":
            raise sqlite3.DatabaseError(f"the copy is damaged: {verdict}")
    finally:
        target.close()
        live.close()


def main() -> int:
    source = Path(sys.argv[1])
    try:
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / "copy.sqlite3"
            copy_database(source, copy)
            with copy.open("rb") as finished:
                shutil.copyfileobj(finished, sys.stdout.buffer)
    except (sqlite3.Error, OSError) as error:
        print(f"copy_sqlite.py: {source}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
