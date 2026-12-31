"""Local readiness check for the dedicated service. No outbound network requests."""
from pathlib import Path
import sqlite3
import stat
import sys

import app
import storage


def check():
    root = storage.DB.parent
    if stat.S_IMODE(root.stat().st_mode) & 0o077:
        raise ValueError("The database directory must be private")
    if not storage.DB.is_file() or not Path(app.GEO).is_file():
        raise ValueError("Database or geolocation file missing")
    # Resolve locally against the installed MMDB. A file that merely opens is insufficient.
    samples = [app.locate(ip) for ip in ("1.1.1.1", "8.8.8.8", "9.9.9.9")]
    if not any(sample[0] != "XX" and sample[2] and sample[3] is not None for sample in samples):
        raise ValueError("No sample returned a city and coordinates")
    with storage.connection(storage.DB.resolve().as_uri() + "?mode=rw") as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        db.execute("BEGIN IMMEDIATE")
        # Exercise the write path without inserting a visit or changing any counter.
        db.execute("INSERT INTO meta VALUES ('preflight-probe','1')")
        db.rollback()
        if not db.execute("SELECT 1 FROM daily WHERE source='legacy' LIMIT 1").fetchone():
            raise ValueError("History missing")
        if not db.execute("SELECT 1 FROM meta WHERE k='key' AND length(value)=64").fetchone():
            raise ValueError("Counter not initialized")
    if not storage.statistics()["pageViews"]:
        raise ValueError("No visits in storage")
    print("Local counter ready")


if __name__ == "__main__":
    try:
        check()
    except (ValueError, OSError, sqlite3.Error) as error:
        sys.exit(str(error))
