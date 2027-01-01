"""Activate just the portfolio counter, or reconcile another legacy export on stdin."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

HOST = 'visits.digadeng.com'
ORIGIN = 'https://diga-deng.github.io'
MAP, TLS, DISPATCH = 'diga-map.service', 'diga-map-https.service', 'dispatch.service'
UNITS = Path('/etc/systemd/system')
DROP = UNITS / (MAP + '.d') / '50-collection.conf'
CONTENT = b'[Service]\nEnvironment=ATLAS_ACCEPT_VISITS=yes\n'
CODE = Path('/opt/diga-map/server')
CTL = '/usr/bin/systemctl'
SAFE = dict(PATH='/usr/sbin:/usr/bin:/sbin:/bin', LANG='C.UTF-8', SYSTEMD_PAGER='cat')
HASHES = {
    UNITS / MAP: '77f8c42a4dd6e234c80b84e03cb41917ade7d69c911276a5ea2fb2ebaf295319',
    UNITS / TLS: '828dcee4533d7ceda42af7ed36457566559f647f8dd85c5889985cdcb1f35c6b',
    Path('/opt/diga-map-https/Caddyfile'): 'ce69f140f6530665a49efc181a765889b10822b56c58131cd904229f030aca45',
    CODE / 'serve.py': '2c9ae0a64b21d80de97d060fcb842db9a63067a5b77fee3e8ccf6cbe3298d923',
    CODE / 'preflight.py': '1f93ecd25c0861d968ef5f2a3af0df15a96266e0efadc1e4b1cb2b6013fe3aaa',
    CODE / 'app.py': 'b3dbcb38494cd2aac8bc5a7f394efffee4c9aeae5b32a0c47c7da7cb14598819',
    CODE / 'storage.py': 'f5d1bf5803a2599394a011072e161951d13183d58039d90ced446f6b37e31308',
    CODE / 'reconcile.py': '585e339a474ba944159c672d0984ce778ff66144c47ae41483c12dd60fa242aa',
}


class Stop(RuntimeError):
    pass


def require(ok, what):
    if not ok:
        raise Stop(what)


def run(*cmd, data=b'', timeout=45):
    out = subprocess.run(cmd, input=data, capture_output=True, env=SAFE, cwd='/', timeout=timeout)
    require(out.returncode == 0, Path(cmd[0]).name + ' failed. Check service status and permissions.')
    return out.stdout


def trusted(path, directory=False):
    for part in [*path.parents, path]:
        mode = part.lstat()
        kind = stat.S_ISREG if part == path and not directory else stat.S_ISDIR
        require(kind(mode.st_mode) and mode.st_uid == 0 and not mode.st_mode & 0o022,
                'Unsafe installation path: ' + str(part))


def field(unit, key):
    return run(CTL, 'show', unit, '--property', key, '--value').decode().strip()


def identity(unit):
    token = field(unit, 'InvocationID')
    require(token and field(unit, 'ActiveState') == 'active', 'Inactive: ' + unit)
    return token


def installed():
    for path, digest in HASHES.items():
        trusted(path)
        require(hashlib.sha256(path.read_bytes()).hexdigest() == digest, 'Unexpected file: ' + path.name)
    enabled = os.path.lexists(DROP)
    if os.path.lexists(DROP.parent):
        trusted(DROP.parent, True)
        require(set(DROP.parent.iterdir()) == ({DROP} if enabled else set()), 'Conflicting map override')
    if enabled:
        trusted(DROP)
        require(DROP.read_bytes() == CONTENT, 'Unexpected collection setting')
    for unit in (TLS, MAP):
        identity(unit)
        wanted = str(DROP) if unit == MAP and enabled else ''
        require(field(unit, 'FragmentPath') == str(UNITS / unit)
                and field(unit, 'DropInPaths') == wanted
                and field(unit, 'NeedDaemonReload') == 'no', 'Unexpected unit or pending change: ' + unit)
    require(field(MAP, 'User') == 'diga-map', 'Unexpected map user')
    return enabled


def request(path, method='GET', origin=ORIGIN):
    cmd = ['/usr/bin/curl', '-q', '--noproxy', '*', '--resolve', HOST + ':443:127.0.0.1',
           '-sS', '--max-time', '6', '-H', 'Origin: ' + origin, '-X', method,
           '-w', '\n%{http_code}|%header{access-control-allow-origin}']
    if method == 'POST':
        # No event ID: even a fully enabled service cannot count this request.
        cmd.extend(['-H', 'Content-Type: text/plain', '--data-binary', '{}'])
    raw = run(*cmd, 'https://' + HOST + path)
    body, meta = raw.rsplit(b'\n', 1)
    code, cors = meta.decode().split('|', 1)
    return int(code), cors, body


def stats():
    status, cors, data = request('/api/stats')
    require((status, cors) == (200, ORIGIN), 'HTTPS statistics or CORS failed')
    doc = json.loads(data)
    require(doc['pageViews'] > 0 and sum(p['views'] for p in doc['places']) == doc['pageViews'],
            'Invalid public statistics')
    return data


def check(enabled):
    for _ in range(35):
        try:
            health = run('/usr/bin/curl', '-q', '--noproxy', '*', '-fsS', '--max-time', '2',
                         'http://127.0.0.1:18437/healthz')
            if json.loads(health).get('ready') is True:
                break
        except Stop:
            pass
        time.sleep(.3)
    else:
        raise Stop('Map health check failed')
    require(installed() == enabled, 'Unexpected collection configuration')
    stats()
    require(request('/api/visit', 'OPTIONS')[:2] == (204, ORIGIN), 'CORS preflight failed')
    require(request('/api/stats', origin='https://example.invalid')[:2] == (403, ''), 'Origin check failed')
    for path in ('/', '/healthz'):
        require(request(path)[0] == 404, 'Private route exposed')
    expected = (400, ORIGIN) if enabled else (503, '')
    require(request('/api/visit', 'POST')[:2] == expected, 'Collection state mismatch')


# Data stays on pipes. Run as the dedicated DB owner using only the verified
# installed helpers. No daily rows, exceptions, or private filenames are echoed.
WORKER = """
import json, os, sys, uuid
from pathlib import Path
os.umask(0o077)
sys.path.insert(0, sys.argv[1])
import reconcile, storage
db = storage.DB
if not db.is_file() or db.is_symlink() or db.parent.is_symlink() or db.parent.stat().st_mode & 0o077:
    raise ValueError()
public = json.loads(sys.stdin.buffer.readline())
doc = reconcile.load_export(sys.stdin.buffer.read())
data = storage.parse_history(doc)
if reconcile.describe(data)['sha256'] != sys.argv[2]:
    raise ValueError()
if public is None:
    backup = db.parent / ('before-sync-' + uuid.uuid4().hex + '.sqlite')
    storage.backup(backup)
    storage.import_history(doc)
print(json.dumps(reconcile.verify(data, public)))
"""


def reconcile(raw, expect, public=None):
    header = json.dumps(json.loads(public) if public else None).encode() + b'\n'
    answer = run('/usr/bin/sudo', '-n', '-u', 'diga-map', '--', '/usr/bin/python3',
                 '-I', '-S', '-B', '-c', WORKER, str(CODE), expect, data=header + raw, timeout=100)
    report = json.loads(answer)
    require(report['legacyMatch'] and (public is None or report['publicMatch']), 'History verification failed')
    return report


def readback(raw, expect):
    # A real visit may arrive between the HTTPS read and the SQLite snapshot.
    for attempt in range(3):
        public = stats()
        try:
            return reconcile(raw, expect, public)
        except Stop:
            if attempt == 2:
                raise Stop('Public totals and data could not be reconciled') from None


def admin(*cmd):
    run('/usr/bin/sudo', '-n', '--', *cmd)


def activate(raw, expect):
    require(raw and re.fullmatch('[a-f0-9]{64}', expect), 'Missing export or invalid digest')
    before = {unit: identity(unit) for unit in (DISPATCH, TLS)}

    def unchanged():
        for unit, token in before.items():
            require(identity(unit) == token, unit + ' changed')

    enabled = installed()
    check(enabled)
    unchanged()
    try:
        reconcile(raw, expect)
    except Stop:
        raise Stop('Import failed. Check export, digest, backup space and permission to run as diga-map.') from None
    report = readback(raw, expect)
    unchanged()
    if enabled:
        return report

    reload_units, restart = (CTL, 'daemon-reload'), (CTL, 'restart', MAP)
    with tempfile.TemporaryDirectory() as folder:
        src = Path(folder) / 'collection.conf'
        src.write_bytes(CONTENT)
        mkdir = ('/usr/bin/mkdir', '-m', '0755', DROP.parent)
        write = ('/usr/bin/install', '-m', '0644', src, DROP)
        remove = ('/usr/bin/unlink', DROP)
        new_dir = not os.path.lexists(DROP.parent)
        for cmd in ([mkdir] if new_dir else []) + [write, remove, reload_units, restart]:
            run('/usr/bin/sudo', '-n', '-l', '--', *cmd)
        require(not installed(), 'Collection state changed during import')
        if new_dir:
            admin(*mkdir)
        trusted(DROP.parent, True)
        require(not os.path.lexists(DROP), 'A new override appeared')
        try:
            admin(*write)
            admin(*reload_units)
            admin(*restart)
            check(True)
            report = readback(raw, expect)
            unchanged()
        except BaseException:
            if os.path.lexists(DROP):
                try:
                    trusted(DROP)
                    require(DROP.read_bytes() == CONTENT, 'Override changed')
                    admin(*remove)
                    admin(*reload_units)
                    admin(*restart)
                    check(False)
                    unchanged()
                except BaseException:
                    raise Stop('Rollback needs inspection. Check the two map units and dispatch.') from None
            raise
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expect', required=True)
    args = parser.parse_args()
    require(os.geteuid() != 0 and sys.version_info[:2] == (3, 12), 'Use the original Ubuntu account')
    limit = 64 * 1024 * 1024
    raw = sys.stdin.buffer.read(limit + 1)
    require(len(raw) <= limit, 'Export too large')
    trusted(UNITS / MAP)
    with (UNITS / MAP).open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = activate(raw, args.expect)
    print('MAP ACTIVE | HTTPS and CORS OK |', report['totalViews'], 'views | history verified')
    print('DISPATCH active | same process')


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except Stop as exc:
        sys.exit('ACTIVATION STOPPED: ' + str(exc))
    except Exception as exc:
        sys.exit('ACTIVATION STOPPED: ' + type(exc).__name__)
