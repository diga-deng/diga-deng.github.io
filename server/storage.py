"""Visitor-map storage. Offline imports are kept separate from newly recorded visits."""
import datetime as dt
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager

DB = Path(os.getenv("ATLAS_DB", "/var/lib/diga-map/views.db"))
SCHEMA = """
CREATE TABLE IF NOT EXISTS daily (
 source TEXT NOT NULL, day TEXT NOT NULL, place TEXT NOT NULL, views INTEGER NOT NULL CHECK(views>0),
 PRIMARY KEY(source,day,place)
);
CREATE TABLE IF NOT EXISTS retry (event TEXT PRIMARY KEY, created INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS retry_expiry ON retry(created);
CREATE TABLE IF NOT EXISTS throttle (token TEXT PRIMARY KEY, minute INTEGER NOT NULL, hits INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS browsers (month TEXT, token TEXT, PRIMARY KEY(month,token));
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

@contextmanager
def connection(path=None):
    db = sqlite3.connect(str(path or DB), timeout=5, uri=True)
    try:
        with db:
            yield db
    finally:
        db.close()

def init():
    with connection() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        db.execute("INSERT OR IGNORE INTO meta VALUES ('key',?)",(os.urandom(32).hex(),))

def canonical(place):
    if not isinstance(place,list) or len(place)!=5:
        raise ValueError("Invalid location")
    country,region,city,lat,lon=place
    if not isinstance(country,str) or not re.fullmatch("[A-Z]{2}",country):
        raise ValueError("Invalid region code")
    for field in (region,city):
        if not isinstance(field,str) or len(field)>200 or any(ord(c)<32 for c in field):
            raise ValueError("Invalid place name")
    if (lat is None)!=(lon is None):
        raise ValueError("Coordinate pair incomplete")
    if lat is not None:
        for n,maximum in [(lat,90),(lon,180)]:
            if type(n) not in (int,float) or not math.isfinite(n) or abs(n)>maximum:
                raise ValueError("Invalid coordinates")
    return json.dumps(place,ensure_ascii=False,separators=(",",":"),allow_nan=False)

def backup(path):
    # SQLite's online backup includes the WAL. Never copy just the database file.
    path=Path(path)
    with path.open("xb"):
        pass
    path.chmod(0o600)
    with connection() as db, connection(path) as target:
        db.backup(target)
        if target.execute("PRAGMA integrity_check").fetchone()!=("ok",):
            raise ValueError("Backup integrity failure")

def parse_history(doc):
    fields = ["day","place","country","region","city","lat","lon","views"]
    if isinstance(doc,dict):
        if doc.get("fields")!=fields or any(len(row)!=len(fields) for row in doc["rows"]):
            raise ValueError("Invalid backup columns")
        doc=[dict(zip(fields,row)) for row in doc["rows"]]
    if not isinstance(doc,list) or not doc:
        raise ValueError("Empty import")
    data={}
    for row in doc:
        if set(row)!=set(fields):
            raise ValueError("Unexpected fields")
        day=dt.date.fromisoformat(row["day"]).isoformat()
        place=canonical([row[k] for k in fields[2:7]])
        if canonical(json.loads(row["place"]))!=place:
            raise ValueError("Place does not match source columns")
        n=row["views"]
        if type(n) is not int or n<=0 or (day,place) in data:
            raise ValueError("Invalid or duplicate record")
        data[day,place]=n
    return data

def import_history(doc):
    data=parse_history(doc)
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        for d,p,n in db.execute("SELECT day,place,views FROM daily WHERE source='legacy'"):
            if data.get((d,p),0)<n:
                raise ValueError("Refusing incomplete or older export")
        db.executemany("INSERT INTO daily VALUES ('legacy',?,?,?) ON CONFLICT(source,day,place) "
                       "DO UPDATE SET views=excluded.views",[(d,p,n) for (d,p),n in data.items()])
        check={(d,p):n for d,p,n in db.execute("SELECT day,place,views FROM daily WHERE source='legacy'")}
        if data!=check: raise ValueError("Import verification failed")
    return {"rows":len(data),"pageViews":sum(data.values()),"through":max(d for d,_ in data)}

def valid_id(value):
    if not isinstance(value,str) or len(value)!=36: return False
    try:
        parsed=uuid.UUID(value)
        return parsed.version==4 and str(parsed)==value
    except ValueError:
        return False

def record(event,ip,place,browser=None,now=None):
    if not valid_id(event) or (browser is not None and not valid_id(browser)):
        raise ValueError("Invalid event")
    encoded=canonical(place)
    now=int(time.time() if now is None else now)
    minute=now//60
    day=dt.datetime.fromtimestamp(now,tz=dt.timezone.utc).date().isoformat()
    month=day[:7]
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        key=bytes.fromhex(db.execute("SELECT value FROM meta WHERE k='key'").fetchone()[0])
        def token(value):
            return hmac.new(key,value.encode(),hashlib.sha256).hexdigest()
        db.execute("DELETE FROM retry WHERE created<?",(now-86400,))
        db.execute("DELETE FROM throttle WHERE minute<?",(minute-1,))
        db.execute("DELETE FROM browsers WHERE month<>?",(month,))
        if db.execute("SELECT 1 FROM retry WHERE event=?",(event,)).fetchone(): return 204
        rate=token("limit/%d/%s"%(minute,ip))
        db.execute("INSERT INTO throttle VALUES(?,?,1) ON CONFLICT(token) DO UPDATE SET hits=hits+1",(rate,minute))
        if db.execute("SELECT hits FROM throttle WHERE token=?",(rate,)).fetchone()[0]>30:
            return 429
        db.execute("INSERT INTO retry VALUES(?,?)",(event,now))
        db.execute("INSERT INTO daily VALUES('current',?,?,1) ON CONFLICT(source,day,place) "
                   "DO UPDATE SET views=views+1",(day,encoded))
        if browser:
            db.execute("INSERT OR IGNORE INTO browsers VALUES(?,?)",(month,token("browser/"+month+"/"+browser)))
            db.execute("INSERT OR IGNORE INTO meta VALUES('since',?)",(day,))
        return 204

def public_places(rows):
    # One pin per city. Preserve every original place key in private storage.
    # When locations disagree, select the most frequent reported coordinate.
    groups=Counter()
    coordinates=defaultdict(Counter)
    for encoded,n in rows:
        country,region,city,lat,lon=json.loads(encoded)
        group=country,region,city
        groups[group]+=n
        if city and lat is not None and lon is not None:
            coordinates[group][round(lat),round(lon)]+=n
    places=[]
    for group,n in sorted(groups.items(),key=lambda pair:(-pair[1],pair[0])):
        country,region,city=group
        points=coordinates[group]
        lat,lon=min(points,key=lambda xy:(-points[xy],xy)) if points else (None,None)
        places.append(dict(country=country,region=region,city=city,views=n,lat=lat,lon=lon))
    return places

def statistics():
    since=None
    month=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
    with connection() as db:
        db.execute("BEGIN")
        rows=db.execute("SELECT place,sum(views) FROM daily GROUP BY place ORDER BY 2 DESC,1").fetchall()
        count=db.execute("SELECT count(*) FROM browsers WHERE month=?",(month,)).fetchone()[0]
        first=db.execute("SELECT value FROM meta WHERE k='since'").fetchone()
        if first: since=max(month+"-01",first[0])
    places=public_places(rows)
    countries={p["country"] for p in places}-{"XX"}
    return {"pageViews":sum(p["views"] for p in places),"countryCount":len(countries),
            "uniqueBrowsers":count,"uniqueSince":since,"places":places}

if __name__=="__main__":
    import argparse,sys
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["init","backup","import","check"])
    p.add_argument("--out")
    p.add_argument("--rows",type=int)
    p.add_argument("--views",type=int)
    args=p.parse_args()
    os.umask(0o077)
    if args.action=="init": init()
    elif args.action=="backup": backup(args.out)
    elif args.action=="import":
        doc=json.load(sys.stdin)
        rows=doc["rows"] if isinstance(doc,dict) else doc
        views=sum(r[-1] if isinstance(r,list) else r["views"] for r in rows)
        if not args.out or len(rows)!=args.rows or views!=args.views:
            raise SystemExit("Expected backup path, source rows and page views")
        backup(args.out)
        print(json.dumps(import_history(doc)))
    else:
        with connection() as db:
            print(db.execute("PRAGMA integrity_check").fetchone()[0])
            print(db.execute("SELECT source,count(*),sum(views) FROM daily GROUP BY source").fetchall())
        print({k:v for k,v in statistics().items() if k!="places"})
