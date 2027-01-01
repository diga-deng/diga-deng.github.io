"""Run the cutover on the test service with a local certificate and fictional daily totals."""
from pathlib import Path
import hashlib
import json
import os
from unittest.mock import patch

import activate_counter as cut
import connect_map
import reconcile
import storage


def rehearse(cert):
    cut.require(os.environ.get('GITHUB_ACTIONS') == 'true' and
                os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted', 'Disposable GitHub runner only')
    cut.require(cert.is_file() and 'map.test' in (cut.UNITS / cut.TLS).read_text(), 'Test service required')
    for script, digest in [('install_https.py',connect_map.INSTALL), ('activate_counter.py',connect_map.ACTIVATE)]:
        cut.require(hashlib.sha256(Path(__file__).with_name(script).read_bytes()).hexdigest()==digest,
                    'Launcher source digest mismatch')
    # The trial uses the modified, loopback-only TLS unit and locally issued certificate.
    hashes = dict(cut.HASHES)
    for file in [cut.UNITS / cut.TLS, Path('/opt/diga-map-https/Caddyfile')]:
        hashes[file] = hashlib.sha256(file.read_bytes()).hexdigest()
    original = cut.run
    def local(*cmd, **kwargs):
        if cmd[0] == '/usr/bin/curl' and '--resolve' in cmd:
            cmd = (*cmd[:-1], '--cacert', str(cert), cmd[-1])
        return original(*cmd, **kwargs)
    # Hosted runners share /opt with the runner group. Simulate the stock
    # Ubuntu parent mode only here, while verifying the real installed files.
    actual_lstat = Path.lstat
    def fixture_lstat(path):
        info = actual_lstat(path)
        if path == Path('/opt'):
            assert path.is_dir() and path.resolve() == path
            return actual_lstat(Path('/'))
        return info
    with patch.object(Path, 'lstat', fixture_lstat), patch.object(cut,'HOST','map.test'), patch.object(cut,'DISPATCH','systemd-journald.service'), \
            patch.object(cut,'HASHES',hashes), patch.object(cut,'run',local):
        # Reset only the test service's start counter after two fresh-install starts.
        # This gives the activation and rollback the same budget as an existing server.
        cut.admin(cut.CTL, 'reset-failed', cut.MAP)
        ident = None
        try:
            for n in (4,4,5):
                doc = [dict(day='2026-01-01', place='["GB","","London",51,0]', country='GB', region='',
                            city='London', lat=51, lon=0, views=n)]
                report = cut.activate(json.dumps(doc).encode(),reconcile.describe(storage.parse_history(doc))['sha256'])
                assert report == dict(legacyMatch=True, currentViews=0, totalViews=n, publicMatch=True)
                if ident is None:
                    ident = cut.identity(cut.MAP)
                assert ident == cut.identity(cut.MAP)
            print('CHECK: enable, CORS, history and repeat import OK. No test visits added.')
        finally:
            if cut.DROP.exists() and cut.DROP.read_bytes() == cut.CONTENT:
                cut.admin('/usr/bin/unlink', cut.DROP)
                cut.admin(cut.CTL, 'daemon-reload')
                cut.admin(cut.CTL, 'restart', cut.MAP)
                cut.check(False)
            assert json.loads(cut.stats())['pageViews'] in (3,4,5)
