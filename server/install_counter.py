"""Install the verified, read-only loopback service. Never change dispatch or networking."""
import argparse
import grp
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import pwd
import re
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

BASE = 'https://raw.githubusercontent.com/diga-deng/diga-deng.github.io'
OLD = '0f9b141c07d228452e6d327a6c2511d3aa35f77d'
STAGER = 'b096da829036795d50f575ca8a38e81202f5b587ed0053a2cc31a39d0f9e5faf'
GEO = 'dc396b232a99182db699de768ac8348556b8c6a4c7c5b2bd50620c521560a9dd'
UNIT_HASH = '77f8c42a4dd6e234c80b84e03cb41917ade7d69c911276a5ea2fb2ebaf295319'
GATE_HASH = '2c9ae0a64b21d80de97d060fcb842db9a63067a5b77fee3e8ccf6cbe3298d923'
UNIT = 'diga-map.service'
ROOT = Path('/opt/diga-map')
STATE = Path('/var/lib/diga-map')
TARGET = Path('/etc/systemd/system') / UNIT
SAFE = dict(PATH='/usr/sbin:/usr/bin:/sbin:/bin', LANG='C.UTF-8', SYSTEMD_PAGER='cat')
ORIGIN = 'https://diga-deng.github.io'


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def call(*cmd, check=True, env=SAFE):
    result = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False, timeout=90)
    if check and result.returncode:
        action = Path(cmd[2]).name if cmd[:2] == ('/usr/bin/sudo', '-n') else Path(cmd[0]).name
        raise RuntimeError(f'{action} failed: {result.stderr.strip()[:240]}')
    return result.stdout.strip()


def admin(command, *args):
    # Only filesystem utilities, an unprivileged system account and the dedicated unit.
    return call('/usr/bin/sudo', '-n', command, *args)


def status(service, field):
    return call('systemctl', 'show', service, '-p', field, '--value', check=False)


def listeners():
    return [row.split()[3] for row in call('ss', '-H', '-ltn', 'sport = :18437').splitlines()]


def sha(path):
    with path.open('rb') as fp:
        return hashlib.file_digest(fp, 'sha256').hexdigest()


def fetch(rev, name, expected, target):
    url = f'{BASE}/{rev}/server/{name}'
    with urllib.request.urlopen(url, timeout=35) as conn:
        need(conn.url == url and conn.status == 200, 'Invalid source URL')
        content = conn.read(256 * 1024)
    need(hashlib.sha256(content).hexdigest() == expected, 'Rejected ' + name)
    target.write_bytes(content)


def audit(database, expect, copy_to=None):
    need(database.is_file() and not database.is_symlink(), 'Missing regular database')
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN')
        need(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'Database integrity failure')
        need(not db.execute("SELECT 1 FROM daily WHERE source != 'legacy' LIMIT 1").fetchone(),
             'Unexpected new data in the stage')
        rows = db.execute("SELECT day,place,views FROM daily ORDER BY day,place").fetchall()
        payload = json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode()
        need(rows and hashlib.sha256(payload).hexdigest() == expect, 'History digest mismatch')
        if copy_to:
            with sqlite3.connect(copy_to) as out:
                db.backup(out)
                need(out.execute('PRAGMA journal_mode=DELETE').fetchone() == ('delete',), 'Snapshot not sealed')
    db.close()
    return sum(row[2] for row in rows)


def prepare(folder, rev, expect, work):
    need(folder.is_dir() and not folder.is_symlink() and folder.stat().st_uid == os.getuid()
         and not (folder.stat().st_mode & 0o077), 'Not a private stage')
    receipt = json.loads((folder/'verified.json').read_bytes())
    need(receipt.get('revision') == OLD and receipt.get('publicMatch') is True
         and receipt.get('legacyMatch') is True and receipt.get('currentViews') == 0,
         'Incomplete stage receipt')
    count = audit(folder/'views.db', expect)
    need(audit(folder/'verified.db', expect, work/'views.db') == count == receipt.get('totalViews'),
         'Backup mismatch')
    need(audit(work/'views.db', expect) == count, 'Snapshot mismatch')
    code = work/'code'
    code.mkdir()
    src = code/'server'
    src.mkdir()
    fetch(OLD, 'stage_counter.py', STAGER, work/'stage_counter.py')
    build = runpy.run_path(str(work/'stage_counter.py'))
    for name in ('app.py', 'preflight.py', 'storage.py', 'reconcile.py'):
        dest = src/name
        shutil.copyfile(folder/'server'/name, dest)
        need(sha(dest) == build['FILES'][name], 'Staged source changed')
    fetch(rev, 'serve.py', GATE_HASH, src/'serve.py')
    fetch(rev, UNIT, UNIT_HASH, work/UNIT)
    build['packages'](code/'deps')
    shutil.copyfile(folder/'city.mmdb', work/'city.mmdb')
    need(sha(work/'city.mmdb') == GEO, 'Unexpected city database')
    env = dict(SAFE, PYTHONPATH=str(code/'deps'), ATLAS_GEO=str(work/'city.mmdb'),
               ATLAS_DB=str(work/'views.db'))
    call('/usr/bin/python3', '-s', '-S', '-B', src/'preflight.py', env=env)
    env['PYTHONPATH'] += ':' + str(src)
    expected = json.loads(call('/usr/bin/python3', '-s', '-S', '-B', '-P', '-c',
                               'import storage,json; print(json.dumps(storage.statistics()))', env=env))
    need(count == expected['pageViews'], 'Stage statistics mismatch')
    call('systemd-analyze', 'verify', work/UNIT)
    print('HISTORY VERIFIED', count, 'views', flush=True)
    return expected


def verify_running(expected):
    def request(path, method='GET'):
        connection = http.client.HTTPConnection('127.0.0.1', 18437, timeout=5)
        try:
            connection.request(method, path, headers={'Origin': ORIGIN})
            response = connection.getresponse()
            return response.status, response.getheader('Access-Control-Allow-Origin'), response.read()
        finally:
            connection.close()
    end = time.monotonic() + 18
    while True:
        try:
            status_code, _, body = request('/healthz')
            need(status_code == 200 and json.loads(body).get('ready'), 'Service not ready')
            break
        except (ConnectionError, OSError):
            need(time.monotonic() < end, 'Loopback timeout')
            time.sleep(.3)
    need(listeners() == ['127.0.0.1:18437'], 'Unexpected listener')
    need(status(UNIT, 'ActiveState') == 'active' and status(UNIT, 'User') == 'diga-map',
         'Service identity mismatch')
    need(request('/api/visit', 'POST')[0] == 503, 'Collection must remain off')
    code, origin, body = request('/api/stats')
    need(code == 200 and origin == ORIGIN and json.loads(body) == expected,
         'Live local statistics mismatch')


def guard():
    need(os.geteuid() != 0 and sys.version_info[:2] == (3, 12) and platform.machine() == 'x86_64',
         'Use the original Ubuntu account and Python 3.12')
    need(not listeners(), 'Port 18437 in use')
    need(status(UNIT,'LoadState') == 'not-found' and not status(UNIT,'DropInPaths'),
         'Existing service or override. Nothing will be replaced')
    for p in (TARGET, STATE, ROOT, Path(str(TARGET)+'.d'), Path('/var/lib/private/diga-map')):
        need(not os.path.lexists(p), 'Existing path, refusing to replace ' + str(p))
    for lookup in (pwd.getpwnam, grp.getgrnam):
        try:
            lookup('diga-map')
        except KeyError:
            continue
        raise ValueError('Existing service account or group')
    check_access()


def check_access():
    # Credential validation (-v) can demand a password despite a matching
    # NOPASSWD command rule. Do not prompt, refresh credentials or change policy.
    try:
        admin('/usr/bin/true')
    except RuntimeError as exc:
        raise RuntimeError('SUDO CHECK FAILED before installation. ' + str(exc)) from None


def install(work, expected, dispatch_id):
    guard()
    steps = [
        ('/usr/sbin/useradd', '--system', '--user-group', '--no-create-home',
              '--home-dir', STATE, '--shell', '/usr/sbin/nologin', 'diga-map'),
        ('/usr/bin/mkdir', '-m', '0755', ROOT),
        ('/usr/bin/cp', '-RP', '--no-preserve=mode,ownership', work/'code'/'server', work/'code'/'deps', ROOT),
        ('/usr/bin/chmod', '-R', 'u=rwX,go=rX', ROOT),
        ('/usr/bin/install', '-m', '0640', '-g', 'diga-map', work/'city.mmdb', ROOT/'city.mmdb'),
        ('/usr/bin/mkdir', '-m', '0700', STATE),
        ('/usr/bin/install', '-m', '0600', '-o', 'diga-map', '-g', 'diga-map',
              work/'views.db', STATE/'views.db'),
        ('/usr/bin/chown','diga-map:diga-map', STATE),
        ('/usr/bin/install', '-m', '0644', work/UNIT, TARGET),
        ('/usr/bin/systemctl','daemon-reload'),
    ]
    # Verify permission for the exact system actions before the first write.
    # Every actual action still goes through sudo -n independently.
    lifecycle = [('/usr/bin/systemctl', op, UNIT) for op in ('start', 'stop', 'enable', 'disable')]
    for step in steps + lifecycle:
        try:
            call('/usr/bin/sudo', '-n', '-l', '--', *step)
        except RuntimeError:
            raise RuntimeError('SUDO POLICY CHECK FAILED before installation for ' + step[0]) from None
    for step in steps:
        admin(*step)
    need(status(UNIT, 'FragmentPath') == str(TARGET) and not status(UNIT,'DropInPaths'),
         'Unexpected unit source')
    try:
        admin('/usr/bin/systemctl','start', UNIT)
        verify_running(expected)
        if dispatch_id:
            need(status('dispatch','ActiveState') == 'active' and
                 status('dispatch','InvocationID') == dispatch_id, 'Dispatch state changed')
        admin('/usr/bin/systemctl','enable', UNIT)
        need(call('systemctl','is-enabled', UNIT) == 'enabled', 'Startup not enabled')
        verify_running(expected)
    except BaseException:
        admin('/usr/bin/systemctl','stop', UNIT)
        admin('/usr/bin/systemctl','disable', UNIT)
        raise
    print('MAP SERVICE OK', expected['pageViews'], 'views | read only | 127.0.0.1:18437')
    if dispatch_id:
        print('DISPATCH active | same process')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision')
    parser.add_argument('digest')
    args = parser.parse_args()
    need(re.fullmatch('[0-9a-f]{40}', args.revision) and re.fullmatch('[0-9a-f]{64}', args.digest),
         'Missing release or digest')
    guard()
    dispatch_id = status('dispatch','InvocationID')
    need(status('dispatch','ActiveState') == 'active' and dispatch_id, 'Check dispatch before installing')
    choices = [p for p in Path.home().glob('diga-map-stage-*') if (p/'verified.json').is_file()]
    need(len(choices) == 1, 'Need exactly one verified staging folder')
    with tempfile.TemporaryDirectory(prefix='map-setup-') as temp:
        expected = prepare(choices[0], args.revision, args.digest, Path(temp))
        install(Path(temp), expected, dispatch_id)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except Exception as exc:
        sys.exit('MAP STOPPED: ' + str(exc))
