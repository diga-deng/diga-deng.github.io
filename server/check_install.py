"""Exercise systemd on a disposable Ubuntu runner with fictional history only."""
from pathlib import Path
import http.client
import json
import os
import sys
import tempfile
import uuid

import install_counter as deploy
import stage_counter as stager
import reconcile
import storage


def check():
    deploy.need(os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted',
                'Use a disposable hosted runner')
    os.umask(0o077)
    revision = os.environ['GITHUB_SHA']
    row = dict(day='2026-01-01', place='["GB","","London",51,0]', country='GB', region='',
               city='London', lat=51, lon=0, views=3)
    data = json.dumps([row]).encode()
    digest = reconcile.describe(storage.parse_history([row]))['sha256']
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as build:
        folder = Path(tmp)
        stager.rehearse(folder, deploy.OLD, data, digest, False)
        options = dict(deploy.SAFE, PYTHONPATH=str(folder/'deps')+':'+str(folder/'server'),
                       ATLAS_GEO=str(folder/'city.mmdb'), ATLAS_DB=str(folder/'views.db'))
        lookup = """import app
places = [app.locate(ip) for ip in ('223.5.5.5','114.114.114.114','119.29.29.29')]
print('CHECK: offline mainland lookup', [(p[0], p[2]) for p in places])
assert any(p[0]=='CN' and p[2] and p[3] is not None for p in places)
"""
        print(deploy.call(sys.executable, '-B', '-s', '-S', '-P', '-c', lookup, env=options))
        expected = deploy.prepare(folder, revision, digest, Path(build))
        deploy.install(Path(build), expected, None)
        h = http.client.HTTPConnection('127.0.0.1',18437,timeout=4)
        h.request('POST', '/api/visit', body=json.dumps(dict(id=str(uuid.uuid4()))),
                  headers={'Origin':deploy.ORIGIN,'Content-Type':'text/plain','X-Real-IP':'223.5.5.5'})
        res = h.getresponse()
        assert res.status == 503
        res.read()
        h.close()
        deploy.verify_running(expected)
        try:
            deploy.guard()
        except ValueError:
            pass
        else:
            raise AssertionError('Repeat installation allowed')
        deploy.admin('/usr/bin/systemctl', 'restart', deploy.UNIT)
        deploy.verify_running(expected)
        print('CHECK: rejected write, refused reinstall, service restart preserved all data')
        import rehearse_https
        rehearse_https.rehearse()
        expected['pageViews'] = expected['places'][0]['views'] = 5
        deploy.verify_running(expected)
        deploy.admin('/usr/bin/systemctl', 'disable', '--now', deploy.UNIT)


if __name__ == '__main__':
    check()
