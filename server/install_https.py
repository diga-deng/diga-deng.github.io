"""Install the isolated TLS endpoint for the read-only visitor counter."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import runpy
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request

HOST = 'visits.digadeng.com'
UNIT = 'diga-map-https.service'
ROOT = Path('/opt/diga-map-https')
TARGET = Path('/etc/systemd/system') / UNIT
STATE = Path('/var/lib/diga-map-https')
BIN = ROOT / 'caddy'
CONF = ROOT / 'Caddyfile'
SYSTEMCTL = '/usr/bin/systemctl'
HASHES = {
    'install_counter.py': 'b6d6f2c9cb35bc8752c44bf2fbb8133369b53d76b92fe32d707891c3f58f49a1',
    'check_https.py': '7569fb4811bfa55363bfd8b66dfde4f69439808cc98f2ba66fa4a4b32e2d082b',
    'map.Caddyfile': 'ce69f140f6530665a49efc181a765889b10822b56c58131cd904229f030aca45',
    UNIT: '828dcee4533d7ceda42af7ed36457566559f647f8dd85c5889985cdcb1f35c6b',
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def check_dns(ip):
    require(ipaddress.IPv4Address(ip).is_global, 'Expected the new static IPv4 address')
    found = {row[4][0] for row in socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)}
    require(found == {ip}, 'DNS not ready for this address. Wait and retry.')


def prepare(work, rev):
    require(re.fullmatch('[a-f0-9]{40}', rev), 'Unexpected revision')
    base = 'https://raw.githubusercontent.com/diga-deng/diga-deng.github.io'
    for name, digest in HASHES.items():
        url = f'{base}/{rev}/server/{name}'
        with urllib.request.urlopen(url, timeout=35) as response:
            require(response.url == url and response.status == 200, 'Unexpected source')
            raw = response.read(256 * 1024)
        require(hashlib.sha256(raw).hexdigest() == digest, 'Source mismatch: ' + name)
        (work / name).write_bytes(raw)
    helper = runpy.run_path(str(work / 'install_counter.py'))
    helper['check_access']()
    runpy.run_path(str(work / 'check_https.py'))['binary'](work/'caddy')
    helper['call'](work/'caddy', 'validate', '--config', work/'map.Caddyfile', '--adapter', 'caddyfile',
                   env=dict(helper['SAFE'], HOME=str(work), MAP_HOST=HOST))
    return helper


def identity(h, unit):
    ident = h['status'](unit, 'InvocationID')
    require(ident and h['status'](unit, 'ActiveState') == 'active', unit + ' is not active')
    return ident


def read_local(h):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            'http://127.0.0.1:18437/api/stats', timeout=5) as response:
        stats = json.loads(response.read())
    require(stats['pageViews'] > 0 and sum(p['views'] for p in stats['places']) == stats['pageViews'],
            'Invalid local counter')
    h['verify_running'](stats)
    return stats


def check_https(h, stats, name, trust):
    def query(path, method='GET'):
        args = ['/usr/bin/curl', '-q', '--noproxy', '*', '--silent', '--show-error',
                '--resolve', name + ':443:127.0.0.1', '--max-time', '5',
                '--header', 'Origin: ' + h['ORIGIN'], '--request', method,
                '--write-out', '%{http_code}|%header{access-control-allow-origin}']
        if trust:
            args.extend(['--cacert', str(trust)])
        args.append('https://' + name + path)
        value = subprocess.run(args, env=h['SAFE'], capture_output=True, timeout=8, check=True).stdout
        content, cors = value.rsplit(b'|', 1)
        return int(content[-3:]), cors.decode(), content[:-3]
    until = time.monotonic() + 100
    while True:
        require(h['status'](UNIT, 'ActiveState') in ('active', 'activating'), 'HTTPS unit not running')
        try:
            code, cors, body = query('/api/stats')
            break
        except subprocess.CalledProcessError:
            require(time.monotonic() < until,
                    'Certificate pending. Confirm DNS and TCP 443. Retry this check later.')
            time.sleep(2)
    require(code == 200 and cors == h['ORIGIN'] and json.loads(body) == stats, 'HTTPS totals or CORS mismatch')
    require(query('/api/visit', 'OPTIONS')[:2] == (204, h['ORIGIN']), 'Preflight mismatch')
    require(query('/api/visit', 'POST')[0] == 503, 'Counter should remain read-only')
    for path in ['/', '/healthz']:
        require(query(path)[0] == 404, 'Unexpected public route')
    require(h['call']('ss', '-H', '-ltn4', 'sport = :443') and
            not h['call']('ss', '-H', '-ltn6', 'sport = :443'), 'Unexpected HTTPS socket')
    require(read_local(h) == stats, 'Counter changed')


def deploy(work, h, dispatch='dispatch.service', name=HOST, trust=None):
    admin, call, status = h['admin'], h['call'], h['status']
    baseline = {unit: identity(h, unit) for unit in (dispatch, h['UNIT'])}
    stats = read_local(h)
    print('CHECK: dispatch and private map active. Read only.', flush=True)
    files = [(work/'caddy', BIN, '0755'), (work/'map.Caddyfile', CONF, '0644'), (work/UNIT, TARGET, '0644')]
    def matches():
        for path, kind, mode in [(ROOT,stat.S_ISDIR,0o755)] + [
                (dest,stat.S_ISREG,int(perm,8)) for _,dest,perm in files]:
            st = path.lstat()
            require(kind(st.st_mode) and st.st_uid == 0 and stat.S_IMODE(st.st_mode) == mode,
                    'Unexpected HTTPS installation: ' + str(path))
        for src, dest, _ in files:
            require(h['sha'](src) == h['sha'](dest), 'Refusing to replace ' + str(dest))
        require(status(UNIT, 'FragmentPath') == str(TARGET) and not status(UNIT, 'DropInPaths'),
                'Unexpected unit or override')
    fresh = not os.path.lexists(TARGET)
    if fresh:
        for path in (ROOT, STATE, Path(str(TARGET)+'.d')):
            require(not os.path.lexists(path), 'Refusing to overwrite ' + str(path))
        require(status(UNIT,'LoadState') == 'not-found' and not status(UNIT,'DropInPaths'), 'Existing HTTPS unit')
        steps = [('/usr/bin/mkdir', '-m', '0755', ROOT)]
        steps.extend(('/usr/bin/install', '-m', perm, src, dest) for src,dest,perm in files)
        steps.append((SYSTEMCTL, 'daemon-reload'))
    else:
        matches()
        steps = []
    running = status(UNIT, 'ActiveState') == 'active'
    if not running:
        require(not call('ss','-H','-ltn','sport = :443'), 'TCP 443 in use. Existing listener left alone.')
    for step in steps + [(SYSTEMCTL, cmd, UNIT) for cmd in ('start', 'stop', 'enable')]:
        call('/usr/bin/sudo','-n','-l','--',*step)
    for step in steps:
        admin(*step)
    matches()
    for unit, before in baseline.items():
        require(identity(h, unit) == before, 'Service state changed: ' + unit)
    if not running:
        admin(SYSTEMCTL, 'start', UNIT)
    print('CHECK: waiting for HTTPS certificate', flush=True)
    try:
        check_https(h, stats, name, trust)
        for unit, before in baseline.items():
            require(identity(h, unit) == before, 'Service state changed: ' + unit)
        admin(SYSTEMCTL, 'enable', UNIT)
        require(call('systemctl','is-enabled',UNIT) == 'enabled', 'HTTPS startup not enabled')
    except BaseException as exc:
        if not running and 'Certificate pending' not in str(exc):
            admin(SYSTEMCTL, 'stop', UNIT)
        raise
    print('MAP HTTPS OK |', stats['pageViews'], 'views | read only | CORS OK')
    print('DISPATCH active | same process')


def main():
    require(len(sys.argv) == 3 and os.geteuid() != 0 and sys.version_info[:2] == (3,12)
            and platform.machine() == 'x86_64', 'Use the original Ubuntu account')
    check_dns(sys.argv[2])
    with tempfile.TemporaryDirectory(prefix='portfolio-https-') as folder:
        work = Path(folder)
        h = prepare(work, sys.argv[1])
        check_dns(sys.argv[2])
        deploy(work, h)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except Exception as exc:
        sys.exit('HTTPS STOPPED: ' + str(exc))
