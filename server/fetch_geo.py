"""Fetch a new DB-IP City Lite MMDB. Attribute DB-IP under CC BY 4.0 on each map page."""
import argparse
import datetime as dt
import gzip
import hashlib
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import tempfile
import time
import urllib.request
import zlib
from http.client import HTTPException

PAGE = "https://db-ip.com/db/download/ip-to-city-lite"
LINK = re.compile(r"https://download\.db-ip\.com/free/dbip-city-lite-(\d{4}-\d\d)\.mmdb\.gz")
MIB = 1024 * 1024


class Listing(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []
        self.files = set()

    def handle_data(self, data):
        self.text.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = (dict(attrs).get("href") or "").strip()
            if href.startswith("//"):
                href = "https:" + href
            if LINK.fullmatch(href):
                self.files.add(href)


def release(html):
    page = Listing()
    page.feed(html)
    page.close()
    text = " ".join(" ".join(page.text).split())
    # DB-IP lists CSV first. Isolate the MMDB table before extracting its checksum.
    parts = re.split(r"\bFormat\s*:?\s+MMDB\b", text, flags=re.I)
    if len(page.files) != 1 or len(parts) != 2:
        raise ValueError("Expected one official City Lite MMDB release")
    url, = page.files
    version = LINK.fullmatch(url).group(1)
    now = dt.datetime.now(dt.timezone.utc).date()
    first = now.replace(day=1)
    if version not in {first.strftime("%Y-%m"), (first - dt.timedelta(days=1)).strftime("%Y-%m")}:
        raise ValueError("Unexpected release month")
    info = re.split(r"\bFormat\s*:?\s+CSV\b|\bCommercial version\b", parts[1], flags=re.I)[0]
    sums = re.findall(r"\bSHA1SUM\s*:?\s*([0-9a-f]{40})\b", info, re.I)
    if len(sums) != 1:
        raise ValueError("Missing or ambiguous MMDB checksum")
    return url, sums[0].lower()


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
    with request(PAGE) as site:
        raw = site.read(2 * MIB + 1)
        if site.status != 200 or len(raw) > 2 * MIB:
            raise ValueError("Invalid release listing")
        url, expected = release(raw.decode("utf-8"))
    # TLS authenticates both hosts. Check the published file checksum, which
    # can describe either the download or its decompressed contents.
    checksum = hashlib.sha1(usedforsecurity=False)
    digest = hashlib.sha256()
    print("Downloading", url.rsplit("/", 1)[1], flush=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".geo-") as output:
        with request(url) as source:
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
