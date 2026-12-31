"""Fetch a new DB-IP City Lite MMDB. Attribute DB-IP under CC BY 4.0 on each map page."""
import argparse
import gzip
import hashlib
import os
from pathlib import Path
import tempfile
import time
import urllib.request
import zlib
from http.client import HTTPException

# Official MMDB release and checksum from https://db-ip.com/db/download/ip-to-city-lite
URL = "https://download.db-ip.com/free/dbip-city-lite-2026-12.mmdb.gz"
# December 2026 copy of the same openly licensed data. No third-party code.
MIRROR = ("https://raw.githubusercontent.com/wp-statistics/DbIP-City-lite/"
          "f3fb4ef40f2c3f3337f0394e687f7401e4753633/dbip-city-lite.mmdb.gz")
EXPECTED = "a7403d07372b8165fa2012ad9fb8ef6aea0b4a1e"
MIB = 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Unexpected download redirect")


def request(url):
    req = urllib.request.Request(url, headers={"Accept-Encoding": "identity", "Accept-Language": "en"})
    return urllib.request.build_opener(NoRedirect()).open(req, timeout=60)


class Limited:
    def __init__(self, src):
        self.src = src
        self.sha1 = hashlib.sha1(usedforsecurity=False)
        self.remaining = 192 * MIB
        self.end = time.monotonic() + 600

    def read(self, size=-1):
        if time.monotonic() > self.end:
            raise TimeoutError("Download took over ten minutes")
        block = self.src.read(min(size, self.remaining + 1) if size >= 0 else self.remaining + 1)
        self.sha1.update(block)
        self.remaining -= len(block)
        if self.remaining < 0:
            raise ValueError("Compressed release too large")
        return block


def fetch(target):
    if os.path.lexists(target):
        raise FileExistsError("Choose a new path for the geolocation database")
    url, expected = URL, EXPECTED
    # TLS authenticates the host. Check the published file checksum, which
    # can describe either the download or its decompressed contents.
    checksum = hashlib.sha1(usedforsecurity=False)
    digest = hashlib.sha256()
    print("Downloading", url.rsplit("/", 1)[1], flush=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".geo-") as output:
        try:
            download = request(url)
        except OSError:
            print("Using December DB-IP data mirror with the same official checksum", flush=True)
            download = request(MIRROR)
        with download as source:
            if source.status != 200:
                raise ValueError("Invalid download response")
            stream = Limited(source)
            with gzip.GzipFile(fileobj=stream, mode="rb") as db:
                while chunk := db.read(MIB):
                    if output.tell() + len(chunk) > 384 * MIB:
                        raise ValueError("Uncompressed release too large")
                    checksum.update(chunk)
                    digest.update(chunk)
                    output.write(chunk)
        if expected not in (checksum.hexdigest(), stream.sha1.hexdigest()):
            raise ValueError("DB-IP MMDB checksum mismatch")
        output.seek(max(0, output.tell() - 131072))
        if b"\xab\xcd\xefMaxMind.com" not in output.read():
            raise ValueError("MMDB metadata marker missing")
        os.fsync(output.fileno())
        os.link(output.name, target)  # same directory, atomic no-clobber publish
    print("Verified DB-IP City Lite. SHA256:", digest.hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="new MMDB path in an existing private directory")
    try:
        fetch(parser.parse_args().target)
    except (OSError, EOFError, HTTPException, ValueError, zlib.error) as exc:
        parser.exit(1, "City Lite download stopped: " + str(exc) + "\n")
