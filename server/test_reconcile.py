import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import uuid
import zipfile

import reconcile
import storage

def row(lat, count, day="2026-11-01"):
    place = ["US", "Washington", "Seattle", lat, -122]
    return dict(day=day, place=storage.canonical(place), views=count,
                country=place[0], region=place[1], city=place[2], lat=lat, lon=place[4])

class Reconcile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(setattr, storage, "DB", storage.DB)
        storage.DB = Path(tmp.name)/"views.db"
        self.rows = [row(47, 1), row(48, 2)]
        self.data = storage.parse_history(self.rows)

    def test_integrity_and_grouping(self):
        storage.init()
        storage.import_history(self.rows)
        public = storage.statistics()
        self.assertEqual(len(public["places"]), 1)
        self.assertEqual(public["places"][0]["views"], 3)
        self.assertEqual(public["places"][0]["lat"], 48)
        self.assertTrue(reconcile.verify(self.data, public)["publicMatch"])
        public["places"][0]["city"] = "Different city"
        with self.assertRaises(ValueError):
            reconcile.verify(self.data, public)
        altered = storage.parse_history([row(47, 2), row(48, 1)])
        self.assertNotEqual(reconcile.describe(self.data), reconcile.describe(altered))
        with self.assertRaises(ValueError):
            reconcile.verify(altered)

    def test_order_and_late_visits(self):
        self.assertEqual(reconcile.describe(self.data),
                         reconcile.describe(storage.parse_history(self.rows[::-1])))
        storage.init()
        storage.import_history(self.rows)
        storage.record(str(uuid.uuid4()), "192.0.2.1", ["XX", "", "", None, None])
        newer = self.rows + [row(48, 3, "2026-11-02")]
        for _ in range(2):
            storage.import_history(newer)
        result = reconcile.verify(storage.parse_history(newer), storage.statistics())
        self.assertEqual((result["currentViews"],result["totalViews"]), (1,7))
        with self.assertRaises(ValueError):
            storage.import_history(self.rows)

    def test_verify_missing_db_is_read_only(self):
        with self.assertRaises(reconcile.sqlite3.OperationalError):
            reconcile.verify(self.data)
        self.assertFalse(storage.DB.exists())

    def test_checksum_and_json(self):
        original = json.dumps(self.rows).encode()
        self.assertEqual(reconcile.load_export(original),self.rows)
        for changed in [False, True]:
            data = io.BytesIO()
            with zipfile.ZipFile(data,"w") as z:
                sums = []
                for name, raw in (("daily.json",original),("daily.sqlite3",b"sample")):
                    sums.append(hashlib.sha256(raw).hexdigest()+"  "+name)
                    z.writestr(name,raw + (b" " if changed and name=="daily.json" else b""))
                z.writestr("SHA256SUMS","\n".join(sums))
            if changed:
                with self.assertRaises(ValueError):
                    reconcile.load_export(data.getvalue())
            else:
                self.assertEqual(reconcile.load_export(data.getvalue()),self.rows)
