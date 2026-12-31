import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import app
import preflight
import storage
from test_counter import row


class Preflight(TestCase):
    def test_no_writes_and_unready_states(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            db = folder / "visits.db"
            geo = folder / "city.mmdb"
            geo.touch()
            with patch.object(storage,"DB",db), patch.object(app,"GEO",str(geo)), \
                    patch.object(app,"locate",return_value=["US","CA","Test",38,-122]) as locate:
                with self.assertRaises(ValueError):
                    preflight.check()
                self.assertFalse(db.exists())
                storage.init()
                with self.assertRaises(ValueError):
                    preflight.check()
                storage.import_history([row(3)])
                before = storage.statistics()
                preflight.check()
                self.assertEqual(before, storage.statistics())
                with storage.connection() as con:
                    self.assertIsNone(con.execute("SELECT 1 FROM meta WHERE k='preflight-probe'").fetchone())
                locate.return_value = app.UNKNOWN
                with self.assertRaises(ValueError):
                    preflight.check()
                os.chmod(folder, 0o755)
                with self.assertRaisesRegex(ValueError, "private"):
                    preflight.check()
