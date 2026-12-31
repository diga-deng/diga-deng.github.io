# Portfolio visitor counter

This directory is a staging source tree. Do not publish it in the Pages root or put a database, IP data, credentials, daily exports or logs into Git.

## Cutover

1. Check available memory, disk, installed proxy, TLS hostname, and whether the loopback port in the example is free. Keep the dispatch service, firewall, and existing virtual hosts unchanged. Use a separate low-privilege service and a new HTTPS host with the current reverse proxy.
2. Install Python 3.10+ in a dedicated virtual environment under /opt/diga-map/venv. Install gunicorn and maxminddb there. Install app.py, storage.py, reconcile.py and preflight.py in /opt/diga-map, owned by root. Keep the deployed code and virtual environment read-only for the service user. Keep /var/lib/diga-map owned by the unprivileged service user with mode 0700.
3. Install the current [DB-IP City Lite MMDB](https://db-ip.com/db/download/ip-to-city-lite) under /var/lib/diga-map/city.mmdb. Verify the provider checksum and validate sample lookups before replacing the file. On refresh keep the previous database until the service restarts and the readiness check passes. The dataset is updated monthly. Retain attribution on both pages that display these data.
4. Run the import and comparison below as the dedicated service user. Repeat before cutover and again after old tabs and caches settle. The source service stays intact.
5. Install the reviewed [diga-map.service](diga-map.service) unit after the local checks pass. Run `systemd-analyze verify` against it on the target host before starting it. Accept only HTTPS through the existing reverse proxy. Route /api/visit and /api/stats to loopback. Overwrite X-Real-IP with the actual connection address, never a client-supplied forwarding header. Disable access logging for this host, cap the body at 512 bytes and apply request limits. Keep /healthz internal. Validate proxy configuration before graceful reload.
6. Verify every source row, the sum, country and city breakdown and an isolated write using a temporary database. Test from the portfolio origin. Confirm that a rejected origin, DNT, GPC, a retried event and a disabled database do not inflate the count. Test from mainland China and an overseas connection. Do not count smoke-test requests as real visits.
7. Change the single base URL in visitors.js to the verified HTTPS host, update the JS and CSS versions in both documents, and ship only the frontend files. Keep the static fallback current. Compare the served HTML and API with the expected counts. Re-export the legacy daily table after old tabs and caches settle and run the importer again to reconcile late arrivals. It updates absolute legacy values and preserves new AWS rows. Never add the snapshot on top of the live count. Do not migrate transient rate keys, salts or retry tokens.
8. For rollback switch only the counter URL back, bump asset versions and preserve both databases. Reconcile the AWS totals before a future switch. Use storage.py backup --out with fresh names for SQLite online backups and verify the integrity and restore path. Keep backups private and off the web root.

## Runtime

The public endpoints provide coarse totals. The current pilot does not infer unique people from historical views. The optional browser field is for consenting browsers only and is aggregated per UTC calendar month. Never join it to a location. New views carry a random retry ID. Raw IPs are used in memory to look up approximate locations and limit requests, never stored in the counter database. Old day-by-place aggregates are retained separately from new views.

## Private migration and verification

Use a complete export of the legacy daily table. Read it twice in full. Compare the two inspection digests, row counts, dates and visit totals before sending one copy over a private channel. An export can be an array of row objects in JSON or the original ZIP with its checksums. The importer uses only the JSON rows from the ZIP. Keep all export and backup paths outside the site, Git, logs and build jobs.

```sh
python3 server/reconcile.py inspect < "$FIRST_EXPORT"
python3 server/reconcile.py inspect < "$SECOND_EXPORT"
```

On the target, set EXPECT to the independently verified digest and EXPORT to the private input path. Run as the service account inside /opt/diga-map. Use a new, private backup location for each import. A digest mismatch rejects the import before writing. A missing legacy row or smaller count rolls back the entire import.

```sh
set -eu
umask 077
cd /opt/diga-map
test -f /var/lib/diga-map/views.db || venv/bin/python storage.py init
work=$(mktemp -d /var/lib/diga-map/verification.XXXXXXXX)
venv/bin/python reconcile.py import --expect "$EXPECT" --backup "$work/before.sqlite" < "$EXPORT"
venv/bin/python preflight.py
venv/bin/python storage.py backup --out "$work/after.sqlite"
ATLAS_DB="$work/after.sqlite" venv/bin/python reconcile.py verify --expect "$EXPECT" < "$EXPORT"
```

The preflight checks permissions, geolocation using the local database, database integrity and a write that it rolls back. It creates no visits. Once the service is running, read the counter through its confirmed HTTPS origin, with COUNTER_ORIGIN set to that origin. Compare the complete public grouping against the live database.

```sh
curl --fail --silent --show-error --max-time 12 --proto '=https' \
  -H 'Origin: https://diga-deng.github.io' -D "$work/headers" \
  "$COUNTER_ORIGIN/api/stats" -o "$work/public.json"
grep -Eiq '^access-control-allow-origin:[[:space:]]*https://diga-deng[.]github[.]io[[:space:]]*$' "$work/headers"
venv/bin/python reconcile.py verify --expect "$EXPECT" --public "$work/public.json" < "$EXPORT"
```

A new visit between the HTTP read and database comparison may cause a mismatch. Repeat the read and comparison. Investigate any persistent difference before changing the portfolio. Keep the source database and the new database intact.

## Regression tests

Run `python3 -m unittest discover -s server -v` from the repository root. The browser suite in `qa/test_map_browser.py` uses an isolated SQLite database and intercepts all browser traffic. It needs Python Playwright and CHROMIUM set to the Chrome or Chromium executable. The separate public checks only use GET. When refreshing the dated fallback, update the fixture totals and map expectations in the browser tests in the same change.
