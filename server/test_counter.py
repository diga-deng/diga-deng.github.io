import datetime
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor
import unittest
import uuid
import app
import storage

NAME=["US","Washington","Seattle",48,-122]
def new(): return str(uuid.uuid4())

def row(views,place=NAME,day="2026-12-30"):
    return dict(day=day,place=storage.canonical(place),country=place[0],region=place[1],
                city=place[2],lat=place[3],lon=place[4],views=views)

class Counter(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        storage.DB=Path(t.name)/"views.db"
        storage.init()
        app.reader=None

    def test_roundtrip(self):
        # Exercise the published aggregate fixture without sending private daily rows to CI.
        snap=json.loads((Path(__file__).resolve().parents[1]/"visits/snapshot.json").read_text())
        rows=[row(p["views"],[p[k] for k in ("country","region","city","lat","lon")]) for p in snap["places"]]
        for _ in range(2):
            storage.import_history(rows)
            t=storage.statistics()
            self.assertEqual((t["pageViews"],t["countryCount"]),(snap["pageViews"],snap["countryCount"]))
        storage.backup(storage.DB.with_name("backup.db"))
        storage.record(new(),"192.0.2.1",NAME)
        self.assertEqual(storage.statistics()["pageViews"],snap["pageViews"]+1)
        storage.import_history(rows)
        self.assertEqual(storage.statistics()["pageViews"],snap["pageViews"]+1)
        with storage.connection(storage.DB.with_name("backup.db")) as db:
            self.assertEqual(db.execute("select sum(views) from daily").fetchone()[0],snap["pageViews"])

    def test_delta(self):
        storage.import_history([row(3)])
        storage.record(new(),"192.0.2.3",NAME)
        storage.import_history([row(4),row(2,app.UNKNOWN)])
        self.assertEqual(storage.statistics()["pageViews"],7)
        self.assertEqual(storage.statistics()["countryCount"],1)
        for bad in [[row(3)], [row(4),row(4)], [row(0)], [row(5),row(3,app.UNKNOWN,day="wrong")],
                    [row(6),dict(row(3,app.UNKNOWN),city="bad")]]:
            with self.assertRaises(ValueError): storage.import_history(bad)
            self.assertEqual(storage.statistics()["pageViews"],7)

    def test_browser_estimate_and_retry(self):
        event,browser=new(),new()
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda n: storage.record(event,"192.0.2.1",NAME,browser),range(14)))
        storage.record(new(),"192.0.2.1",NAME,browser)
        storage.record(new(),"192.0.2.1",NAME,new())
        stats=storage.statistics()
        self.assertEqual((stats["pageViews"],stats["uniqueBrowsers"]),(3,2))
        for key in ("192.0.2.1",browser,event,"day","token","key"):
            self.assertNotIn(key,json.dumps(stats))
        with storage.connection() as db:
            dump="\n".join(db.iterdump())
            self.assertNotIn("192.0.2.1",dump)
            self.assertNotIn(browser,dump)

    def test_rate(self):
        codes=[storage.record(new(),"192.0.2.1",NAME,now=300) for _ in range(31)]
        self.assertEqual(codes,[204]*30+[429])
        self.assertEqual(storage.record(new(),"192.0.2.1",NAME,now=360),204)

    def test_wsgi(self):
        class Reader:
            def get(self,ip):
                return {"country":{"iso_code":"GB"},"city":{"names":{"en":"London"}},"location":{"latitude":51.52,"longitude":-0.14}}
        app.reader=Reader()
        def request(payload=None,**kwargs):
            body=json.dumps({"id":new()} if payload is None else payload).encode()
            env=dict(REQUEST_METHOD="POST",PATH_INFO="/api/visit",HTTP_ORIGIN=app.ORIGIN,REMOTE_ADDR="127.0.0.1",
                     HTTP_X_REAL_IP="192.0.2.8", CONTENT_TYPE="text/plain",CONTENT_LENGTH=str(len(body)))
            env["wsgi.input"]=io.BytesIO(body)
            env.update(kwargs)
            result={}
            response=b"".join(app.application(env,lambda s,h:result.update(code=int(s.split()[0]),headers=dict(h))))
            if env["HTTP_ORIGIN"]==app.ORIGIN: self.assertEqual(result["headers"]["Access-Control-Allow-Origin"],app.ORIGIN)
            return result["code"],json.loads(response or b"null")
        self.assertEqual(request(HTTP_ORIGIN="https://example.com")[0],403)
        self.assertEqual(request(REMOTE_ADDR="192.0.2.1")[0],403)
        self.assertEqual(request(HTTP_SEC_GPC="1")[0],204)
        self.assertEqual(request(HTTP_DNT="1")[0],204)
        self.assertEqual(request({"id":"a"})[0],400)
        self.assertEqual(request(CONTENT_LENGTH="9999")[0],413)
        self.assertEqual(request(REQUEST_METHOD="OPTIONS")[0],204)
        self.assertEqual(request()[0],204)
        code,stats=request(REQUEST_METHOD="GET",PATH_INFO="/api/stats")
        self.assertEqual((code,stats["pageViews"]),(200,1))
        self.assertEqual(stats["places"][0]["lat"],52)
        self.assertEqual(request(REQUEST_METHOD="GET",PATH_INFO="/healthz")[0],200)

if __name__=="__main__": unittest.main()
