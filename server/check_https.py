"""Public release verification and loopback-only HTTPS tests on a disposable runner."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.request


URL = 'https://github.com/caddyserver/caddy/releases/download/v2.11.9/caddy_2.11.9_linux_amd64.tar.gz'
DIGEST = '5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb'


def binary(dest):
    with urllib.request.urlopen(URL, timeout=45) as resp:
        source = resp.read(20000001)
    if hashlib.sha256(source).hexdigest() != DIGEST:
        raise ValueError('Download checksum mismatch')
    with tarfile.open(fileobj=io.BytesIO(source),mode='r:gz') as tar:
        entry = tar.getmember('caddy')
        if not entry.isfile() or entry.size > 100000000:
            raise ValueError('Invalid release archive')
        with tar.extractfile(entry) as exe:
            dest.write_bytes(exe.read())
    dest.chmod(0o700)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps([self.path, self.headers.get_all('X-Real-IP'),
                                     self.headers.get('Cookie'), self.headers.get('Authorization')]).encode())

    do_POST = do_GET


def check():
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(('127.0.0.1',0), Handler) as http:
        home = Path(tmp)
        exe = home/'caddy'
        binary(exe)
        env = dict(PATH='/usr/bin:/bin',HOME=tmp,MAP_HOST='map.example.org')
        conf = Path(__file__).with_name('map.Caddyfile').resolve()
        subprocess.run([exe,'validate','--config',conf,'--adapter','caddyfile'],env=env,check=True)
        # A network prefix such as tcp4/ is accepted on the web listener
        # but can be interpreted as part of the ACME challenge hostname.
        assert '    bind 0.0.0.0' in conf.read_text().splitlines()
        assert 'tcp4/' not in conf.read_text()
        print('CHECK: production HTTPS configuration validated without starting it',flush=True)
        env['MAP_HOST']='map.test'
        config=conf.read_text().replace(':443 {',':18438 {').replace('bind 0.0.0.0','bind 127.0.0.1')
        config=config[:config.index('    tls {')]+'    tls cert.pem key.pem\n'+config[config.index('    header {'):]
        config=config.replace('127.0.0.1:18437','127.0.0.1:'+str(http.server_port))
        (home/'Caddyfile').write_text(config)
        subprocess.run(['openssl','req','-new','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1',
                        '-nodes','-x509','-days','1','-subj','/CN=map.test','-addext','subjectAltName=DNS:map.test',
                        '-keyout','key.pem','-out','cert.pem'],cwd=home,env=env,check=True)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        proc=subprocess.Popen([exe,'run','--config','Caddyfile'],cwd=home,env=env)
        try:
            for _ in range(60):
                assert proc.poll() is None
                if subprocess.check_output(['ss','-H','-ltn','sport = :18438']): break
                time.sleep(.15)
            assert not subprocess.check_output(['ss','-H','-lun','sport = :18438'])
            def request(path, method='GET'):
                cmd=['curl','-q','--noproxy','*','--resolve','map.test:18438:127.0.0.1','-sS',
                     '--max-time','6','--cacert','cert.pem','-H','X-Real-IP: 192.0.2.22',
                     '-H','Cookie: x=y','-H','Authorization: test','-X',method,
                     '-w','%{http_code}','https://map.test:18438'+path]
                body=subprocess.check_output(cmd,cwd=home,env=env)
                return int(body[-3:]),body[:-3]
            for path,method in [('/api/visit','POST'),('/api/stats','GET')]:
                code,body=request(path,method)
                assert code==200 and json.loads(body)==[path,['127.0.0.1'],None,None]
            for path,method in [('/healthz','GET'),('/','GET'),('/api/stats','POST'),('/api/visit','GET')]:
                assert request(path,method)[0]==404
            print('CHECK: local HTTPS routes, client address replacement and private health endpoint OK')
        finally:
            proc.terminate()
            proc.wait(timeout=8)
            http.shutdown()


if __name__=='__main__':
    check()
