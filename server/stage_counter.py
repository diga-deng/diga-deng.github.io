"""Rehearse the visitor counter on Ubuntu 24.04. No system changes or public listener."""
import argparse
import base64
import getpass
import gzip
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import warnings
import zipfile

ORIGIN = 'https://diga-deng.github.io'
REPO = 'https://raw.githubusercontent.com/diga-deng/diga-deng.github.io'
FILES = {
    'storage.py': 'f5d1bf5803a2599394a011072e161951d13183d58039d90ced446f6b37e31308',
    'app.py': 'b3dbcb38494cd2aac8bc5a7f394efffee4c9aeae5b32a0c47c7da7cb14598819',
    'preflight.py': '1f93ecd25c0861d968ef5f2a3af0df15a96266e0efadc1e4b1cb2b6013fe3aaa',
    'reconcile.py': '585e339a474ba944159c672d0984ce778ff66144c47ae41483c12dd60fa242aa',
    'fetch_geo.py': 'b134953ecf9c47691bfebb7eb7a824860b63c2ab34a07be19c2e626f7f5bffb7',
}
# These three Linux wheels contain only importable packages and metadata.
# No builds, dependency resolution, system packages, or global installations.
WHEELS = {
    'gunicorn-27.0.1-py3-none-any.whl': '378b26b9a38adcf4592f28828233c1716acc55e833ea06bf48719782efaa0d10',
    'packaging-26.4-py3-none-any.whl': '81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2',
    'maxminddb-3.3.0-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl':
        '467dbdc1057ef3654d67caf5786aefca06875601620d9b82b431863d95caf29b',
}
MIB = 1024 * 1024


def require(value, why):
    if not value:
        raise ValueError(why)


def download(url, expected=None):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=35) as conn:
                require(conn.url == url and conn.status == 200, 'Unexpected download destination')
                data = conn.read(4 * MIB + 1)
            require(0 < len(data) <= 4 * MIB, 'Bad download size')
            if expected:
                require(hashlib.sha256(data).hexdigest() == expected, 'File failed SHA256 check')
            return data
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise
            time.sleep(2 ** (attempt + 1))


def packages(directory):
    directory.mkdir()
    for name, expected in WHEELS.items():
        pkg, version, _ = name.split('-', 2)
        print('Checking', pkg, version, flush=True)
        info = json.loads(download(f'https://pypi.org/pypi/{pkg}/{version}/json'))
        item, = [w for w in info['urls'] if w['filename'] == name and not w.get('yanked')]
        require(item['url'].startswith('https://files.pythonhosted.org/packages/') and
                item['digests']['sha256'] == expected, 'Unexpected package metadata')
        with zipfile.ZipFile(io.BytesIO(download(item['url'], expected))) as z:
            for member in z.infolist():
                member_path = Path(member.filename)
                require(not member_path.is_absolute() and '..' not in member_path.parts
                        and not member_path.parts[0].endswith('.data'), 'Unexpected wheel layout')
            z.extractall(directory)


def unpack(line):
    line = line.strip()
    require(line.startswith('DIGA1-') and len(line) < 4000, 'Copy the complete DIGA1- line')
    try:
        packed = base64.b64decode(line[6:], altchars=b'-_', validate=True)
        raw = gzip.decompress(packed)
        require(len(raw) < 2 * MIB, 'Input too large')
        json.loads(raw)
        return raw
    except Exception:
        raise ValueError('Invalid data line. Copy the entire line.') from None


def private_data():
    require(sys.stdin.isatty(), 'Run this step in an interactive SSH terminal')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        return unpack(getpass.getpass('PASTE DATA (hidden), then press Enter: '))


def readback(proc):
    end = time.monotonic() + 20
    while True:
        require(proc.poll() is None, 'Test worker stopped')
        conn = http.client.HTTPConnection('127.0.0.1', 18437, timeout=6)
        try:
            conn.request('GET', '/healthz')
            response = conn.getresponse()
            require(response.status == 200 and json.loads(response.read()).get('ready'), 'Health check failed')
            break
        except ConnectionRefusedError:
            require(time.monotonic() < end, 'Worker startup timeout')
            time.sleep(.2)
        finally:
            conn.close()
    conn = http.client.HTTPConnection('127.0.0.1', 18437, timeout=6)
    try:
        conn.request('GET', '/api/stats', headers={'Origin': ORIGIN})
        response = conn.getresponse()
        require(response.status == 200 and response.getheader('Access-Control-Allow-Origin') == ORIGIN,
                'Cross-origin verification failed')
        return response.read()
    finally:
        conn.close()


def rehearse(folder, revision, data, digest, self_test):
    folder = folder.resolve()
    source = folder / 'server'
    source.mkdir()
    deps = folder / 'deps'
    print('Checking counter files', flush=True)
    for name, check in FILES.items():
        content = download(f'{REPO}/{revision}/server/{name}', check)
        (source / name).write_bytes(content)
    # Keep the staging copy, verified backup, and transient HTTP test database separate.
    db = folder / 'views.db'
    geo = folder / 'city.mmdb'
    env = dict(PATH='/usr/bin:/bin', LANG='C.UTF-8', PYTHONPATH=str(deps),
               ATLAS_DB=str(db), ATLAS_GEO=str(geo), PYTHONDONTWRITEBYTECODE='1')
    python = [sys.executable, '-s', '-S', '-B']

    def run(*args, stdin=None, dbpath=db, report=False):
        p = subprocess.run([*python, *args], cwd=source, env={**env, 'ATLAS_DB': str(dbpath)},
                           input=stdin, check=True, stdout=subprocess.PIPE if report else None)
        return json.loads(p.stdout) if report else None

    report = run('reconcile.py', 'inspect', stdin=data, report=True)
    if self_test:
        digest = report['sha256']
    require(report['sha256'] == digest, 'History digest mismatch. Import cancelled')
    run('storage.py', 'init')
    run('reconcile.py', 'import', '--expect', digest, '--backup', folder / 'before.db',
        stdin=data, report=True)
    backup = folder / 'verified.db'
    run('storage.py', 'backup', '--out', backup)
    saved = run('reconcile.py', 'verify', '--expect', digest, stdin=data, dbpath=backup, report=True)
    require(saved['legacyMatch'] and saved['currentViews'] == 0, 'Backup mismatch')
    print('HISTORY OK', report['rows'], 'rows', report['pageViews'], 'views', report['countries'],
          'countries', report['cities'], 'cities', flush=True)
    packages(deps)
    run('fetch_geo.py', geo)
    run('preflight.py')
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        replica = Path(tmp) / 'test.db'
        run('storage.py', 'backup', '--out', replica)
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(('127.0.0.1', 18437))
        proc = subprocess.Popen([*python, '-m', 'gunicorn', '--bind', '127.0.0.1:18437',
                                 '--workers', '1', '--threads', '3', '--timeout', '15',
                                 '--log-level', 'warning', 'app:application'], cwd=source,
                                env={**env, 'ATLAS_DB': str(replica)}, start_new_session=True)
        try:
            stats = readback(proc)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
        public = Path(tmp) / 'stats.json'
        public.write_bytes(stats)
        checked = run('reconcile.py', 'verify', '--expect', digest, '--public', public,
                      stdin=data, report=True)
        require(checked['legacyMatch'] and checked['publicMatch'] and checked['currentViews'] == 0,
                'Local HTTP and storage counts differ')
    (folder / 'verified.json').write_text(json.dumps(dict(revision=revision, **checked)))
    print('MAP TEST OK', checked['totalViews'], 'views | loopback test stopped', flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision')
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument('--expect')
    choice.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    require(re.fullmatch('[0-9a-f]{40}', args.revision), 'Invalid revision')
    require(os.geteuid() != 0, 'Use your normal Ubuntu account')
    require(sys.version_info[:2] == (3, 12) and platform.machine() == 'x86_64', 'Need x86_64 Python 3.12')
    if args.self_test:
        synthetic = [dict(day='2026-01-01', place='["GB","","London",51,0]', country='GB',
                          region='', city='London', lat=51, lon=0, views=3)]
        line = 'DIGA1-' + base64.urlsafe_b64encode(gzip.compress(json.dumps(synthetic).encode())).decode()
        with tempfile.TemporaryDirectory() as tmp:
            rehearse(Path(tmp), args.revision, unpack(line), None, True)
        return
    require(re.fullmatch('[a-f0-9]{64}', args.expect), 'Invalid digest')
    require(shutil.disk_usage(Path.home()).free > 1024 * MIB, 'Need at least 1 GiB free')
    data = private_data()
    new = Path(tempfile.mkdtemp(prefix='diga-map-stage-', dir=Path.home()))
    print('Private folder:', new.name, flush=True)
    try:
        rehearse(new, args.revision, data, args.expect, False)
    finally:
        state = subprocess.run(['/usr/bin/systemctl', 'is-active', 'dispatch'], capture_output=True,
                               text=True).stdout.strip()
        print('DISPATCH', state or 'unknown')


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        sys.exit(f'MAP STOPPED ({type(e).__name__}): {e}')
