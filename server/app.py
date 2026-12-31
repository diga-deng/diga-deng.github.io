"""Run behind a loopback-only reverse proxy which replaces X-Real-IP."""
import ipaddress
import json
import os
import re
import storage

ORIGIN="https://diga-deng.github.io"
GEO=os.environ.get("ATLAS_GEO","/var/lib/diga-map/city.mmdb")
reader=None
UNKNOWN=["XX","","",None,None]

def locate(ip):
    global reader
    if reader is None:
        import maxminddb
        reader=maxminddb.open_database(GEO)
    payload=reader.get(ip) or {}
    code=(payload.get("country") or {}).get("iso_code","XX")
    if not isinstance(code,str) or not re.fullmatch("[A-Z]{2}",code): code="XX"
    def english(obj):
        return ((obj or {}).get("names") or {}).get("en","")
    region=english((payload.get("subdivisions") or [{}])[0])
    city=english(payload.get("city"))
    coords=payload.get("location") or {}
    x,y=coords.get("latitude"),coords.get("longitude")
    if not city or x is None or y is None: x=y=None
    else: x,y=round(x),round(y)
    place=[code,region,city,x,y]
    storage.canonical(place)
    return place

def application(env,start_response):
    origin=env.get("HTTP_ORIGIN")
    headers=[("Cache-Control","no-store"),("Vary","Origin"),("X-Content-Type-Options","nosniff")]
    if origin==ORIGIN:
        headers.extend([("Access-Control-Allow-Origin",ORIGIN),("Access-Control-Allow-Methods","GET, POST, OPTIONS"),
                        ("Access-Control-Allow-Headers","Content-Type")])
    def reply(code,obj=None):
        body=b"" if obj is None else json.dumps(obj,separators=(",",":"),allow_nan=False).encode()
        from http import HTTPStatus
        h=list(headers)
        if code!=204:
            h.extend([("Content-Type","application/json; charset=utf-8"),("Content-Length",str(len(body)))])
        start_response(str(code)+" "+HTTPStatus(code).phrase,h)
        return [body]
    path=env.get("PATH_INFO")
    method=env.get("REQUEST_METHOD")
    if origin and origin!=ORIGIN: return reply(403)
    if path not in ("/api/visit","/api/stats","/healthz"): return reply(404)
    if method=="OPTIONS": return reply(204)
    if path=="/healthz" and method=="GET":
        try:
            locate("1.1.1.1")
            if not storage.statistics()["pageViews"]: return reply(503)
        except Exception:
            return reply(503)
        return reply(200,{"ready":True})
    if path=="/api/stats" and method=="GET": return reply(200,storage.statistics())
    if method!="POST" or path!="/api/visit": return reply(405)
    if origin!=ORIGIN or env.get("REMOTE_ADDR") not in ("127.0.0.1","::1"): return reply(403)
    if env.get("HTTP_SEC_GPC")=="1" or env.get("HTTP_DNT")=="1": return reply(204)
    if env.get("CONTENT_TYPE","").split(";")[0].lower() not in ("text/plain","application/json"): return reply(415)
    try:
        size=int(env.get("CONTENT_LENGTH") or "0")
        if not 0<size<=512: return reply(413)
        body=json.loads(env["wsgi.input"].read(size).decode("utf-8"))
        if not isinstance(body,dict) or set(body)-{"id","browserId"}: return reply(400)
        if not storage.valid_id(body.get("id")): return reply(400)
        ip=str(ipaddress.ip_address(env.get("HTTP_X_REAL_IP","")))
    except (ValueError,TypeError): return reply(400)
    try:
        geo=locate(ip)
    except Exception:
        # Keep genuine views when the local DB is being replaced.
        geo=UNKNOWN
    try:
        return reply(storage.record(body["id"],ip,geo,body.get("browserId")))
    except ValueError: return reply(400)
