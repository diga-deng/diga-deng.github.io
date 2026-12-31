"""Validate a private export, import it with a backup, or check an installed counter."""
import argparse
from collections import Counter
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import zipfile

import storage

def load_export(raw):
    if raw.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            for name in ("daily.json", "daily.sqlite3", "SHA256SUMS"):
                if z.namelist().count(name) != 1 or z.getinfo(name).file_size > 64 * 1024 * 1024:
                    raise ValueError("Missing, duplicated or oversized archive member")
            sums = dict(line.split()[::-1] for line in z.read("SHA256SUMS").decode("ascii").splitlines())
            for name in ("daily.json", "daily.sqlite3"):
                if sha256(z.read(name)).hexdigest() != sums.get(name):
                    raise ValueError("Archive checksum mismatch")
            raw = z.read("daily.json")
    return json.loads(raw)

def describe(data):
    ordered = sorted((day, place, n) for (day, place), n in data.items())
    payload = json.dumps(ordered, ensure_ascii=False, separators=(",", ":")).encode()
    locations = storage.public_places((p, n) for _, p, n in ordered)
    return dict(rows=len(ordered), pageViews=sum(data.values()),
                first=ordered[0][0], through=ordered[-1][0],
                countries=len({r["country"] for r in locations} - {"XX"}),
                cities=sum(bool(r["city"]) for r in locations),
                withoutCity=sum(r["views"] for r in locations if not r["city"]),
                sha256=sha256(payload).hexdigest())

def verify(data, public=None):
    # mode=ro avoids creating a fresh, empty database on a misconfigured host.
    with storage.connection(storage.DB.resolve().as_uri()+"?mode=ro") as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("Database integrity failure")
        legacy = {(d,p):n for d,p,n in db.execute("SELECT day,place,views FROM daily WHERE source='legacy'")}
        if legacy != data:
            raise ValueError("Legacy day/place rows differ from the input")
        current = db.execute("SELECT place,views FROM daily WHERE source='current'").fetchall()
        if db.execute("SELECT 1 FROM daily WHERE source NOT IN ('legacy','current') LIMIT 1").fetchone():
            raise ValueError("Unrecognized source")
    places = Counter()
    for (_,place),n in legacy.items():
        places[place] += n
    for place,n in current:
        places[place] += n
    expected = storage.public_places(places.items())
    total = sum(places.values())
    if public is not None:
        def ordered(rows):
            return sorted(json.dumps(row,sort_keys=True) for row in rows)
        countries = len({r["country"] for r in expected}-{"XX"})
        if (public.get("pageViews") != total or public.get("countryCount") != countries
                or ordered(public.get("places",[])) != ordered(expected)):
            raise ValueError("Readback differs from database. Check for new visits and refresh the readback.")
    return dict(legacyMatch=True, currentViews=sum(n for _,n in current),
                totalViews=total, publicMatch=True if public is not None else None)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["inspect","import","verify"])
    parser.add_argument("--expect", help="Digest from an independently verified export")
    parser.add_argument("--public", type=Path, help="Local JSON readback of this counter's GET /api/stats")
    parser.add_argument("--backup", type=Path, help="New path for an online SQLite backup")
    args = parser.parse_args()
    os.umask(0o077)
    doc = load_export(sys.stdin.buffer.read())
    data = storage.parse_history(doc)
    report = describe(data)
    if args.action != "inspect":
        if report["sha256"] != args.expect:
            parser.error("Use --expect with the matching digest. No import performed.")
        if args.action == "import":
            if not args.backup or not storage.DB.is_file():
                parser.error("Initialize the target first and supply a fresh --backup path")
            storage.backup(args.backup)
            storage.import_history(doc)
        report.update(verify(data, json.loads(args.public.read_bytes()) if args.public else None))
    print(json.dumps(report, sort_keys=True))

if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, zipfile.BadZipFile) as error:
        sys.exit(f"Reconciliation failed ({type(error).__name__}): {error}")
