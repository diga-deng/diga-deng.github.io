"""Exercise the real service unit on loopback, never contact a certificate authority."""
import os
from pathlib import Path
import socket
import tempfile

import install_https as tls


def rehearse():
    tls.require(os.environ.get('GITHUB_ACTIONS') == 'true' and
                os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted', 'Use disposable GitHub runner')
    try:
        values = {row[4][0] for row in socket.getaddrinfo(tls.HOST, 443, type=socket.SOCK_STREAM)}
        print('CHECK: published map DNS', sorted(values), flush=True)
    except OSError:
        print('CHECK: DNS not yet available')
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        h = tls.prepare(work, os.environ['GITHUB_SHA'])
        cert, key = work/'cert.pem', work/'key.pem'
        h['call']('openssl','req','-new','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1',
                  '-nodes','-x509','-days','1','-subj','/CN=map.test','-addext','subjectAltName=DNS:map.test',
                  '-keyout',key,'-out',cert)
        unit = work/tls.UNIT
        unit.write_text(unit.read_text().replace('Environment=MAP_HOST='+tls.HOST,
                        f'Environment=MAP_HOST=map.test\nLoadCredential=cert.pem:{cert}\nLoadCredential=key.pem:{key}'))
        config = work/'map.Caddyfile'
        src = config.read_text().replace('bind tcp4/0.0.0.0','bind tcp4/127.0.0.1')
        credentials = '/run/credentials/'+tls.UNIT+'/'
        local = src[:src.index('    tls {')]+f'    tls {credentials}cert.pem {credentials}key.pem\n'+src[src.index('    header {'):]
        assert 'bind tcp4/127.0.0.1' in local and 'issuer acme' not in local and tls.HOST not in unit.read_text()
        config.write_text(local)
        try:
            for attempt in range(2):
                tls.deploy(work,h,'systemd-journald.service','map.test',cert)
                if attempt == 0:
                    running = tls.identity(h, tls.UNIT)
                assert tls.identity(h, tls.UNIT) == running
            assert not h['call']('ss', '-H', '-lun', 'sport = :443')
            print('CHECK: verified HTTPS systemd isolation, retry, CORS and read-only mode')
            import rehearse_activation
            rehearse_activation.rehearse(cert)
        finally:
            h['admin'](tls.SYSTEMCTL, 'disable', '--now', tls.UNIT)
