"""Bring up HTTPS, then import a private copy of the cumulative history and enable the map."""
import argparse
import base64
import getpass
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request
import warnings

SOURCE = 'https://raw.githubusercontent.com/diga-deng/diga-deng.github.io'
INSTALL = '51dfaaebc4af2098e45e365c0543025389f20f05b9b0fe192d9f5f2b57e601fe'
ACTIVATE = '9a818c40b5437d486e38eadb0e322ab78b3bc79c9645d6441407f19a6f71bdfc'
DROP = Path('/etc/systemd/system/diga-map.service.d/50-collection.conf')
PYTHON = '/usr/bin/python3'


def fetch(tmp, revision, name, digest):
    url = f'{SOURCE}/{revision}/server/{name}'
    with urllib.request.urlopen(url, timeout=40) as source:
        data = source.read(256 * 1024)
        if source.url != url or source.status != 200 or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f'Unverified file: {name}')
    dest = tmp / name
    dest.write_bytes(data)
    return dest


def unpack(text):
    if not text.startswith('DIGA1-') or len(text) > 3900:
        raise ValueError('Paste the entire DIGA1- line.')
    packed = base64.b64decode(text[6:], altchars=b'-_', validate=True)
    with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
        raw = stream.read(2**21)
    if len(raw) == 2**21 or not isinstance(json.loads(raw), (list, dict)):
        raise ValueError('Invalid history data')
    return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision')
    parser.add_argument('address')
    parser.add_argument('digest')
    args = parser.parse_args()
    if (os.geteuid() == 0 or sys.version_info[:2] != (3, 12) or
            not re.fullmatch('[a-f0-9]{40}', args.revision) or
            not re.fullmatch('[a-f0-9]{64}', args.digest)):
        raise ValueError('Use the original Ubuntu account and the full command.')
    if not sys.stdin.isatty():
        raise ValueError('Use an interactive SSH terminal.')
    with tempfile.TemporaryDirectory(prefix='map-connect-') as folder:
        tmp = Path(folder)
        activate = fetch(tmp, args.revision, 'activate_counter.py', ACTIVATE)
        if not os.path.lexists(DROP):
            install = fetch(tmp, args.revision, 'install_https.py', INSTALL)
            subprocess.run([PYTHON, '-I', install, args.revision, args.address], check=True)
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            line = getpass.getpass('PASTE DATA (hidden), then press Enter: ')
        raw = unpack(line.strip())
        subprocess.run([PYTHON, '-I', activate, '--expect', args.digest], input=raw, check=True)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
    except (EOFError, KeyboardInterrupt):
        sys.exit('Stopped before activation.')
    except Exception as exc:
        sys.exit('CONNECTION STOPPED: ' + str(exc)[:160])
