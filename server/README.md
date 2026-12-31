# Portfolio visitor counter

This directory is a staging source tree. Do not publish it in the Pages root or put a database, IP data, credentials, daily exports or logs into Git.

## Cutover

1. Check available memory, disk, installed proxy, TLS hostname, and whether the loopback port in the example is free. Keep the dispatch service, firewall, and existing virtual hosts unchanged. Use a separate low-privilege service and a new HTTPS host with the current reverse proxy.
2. Rehearse the import privately as the existing Ubuntu user on x86_64 Ubuntu 24.04, using stage_counter.py with a verified digest. Keep its folder private. Do not send private exports to CI.
3. Run install_counter.py as the same unprivileged user with the reviewed revision and expected digest. The installer needs passwordless sudo for local service management. It refuses to replace an existing account, database, service, or listener. Verified app modules and isolated Python dependencies live under /opt/diga-map. Only the dedicated non-login service account has write access to its database under /var/lib/diga-map.
4. The service starts on loopback in read-only mode. The unit has ATLAS_ACCEPT_VISITS=no and refuses POST traffic. Verify /healthz and /api/stats locally. Leave the source counter unchanged. A prepared service can be stopped with sudo systemctl disable --now diga-map.service while retaining both copies. A failed partial install leaves the new paths for inspection.
5. Before any DNS or firewall changes verify a stable address, all existing host bindings and ingress rules. Use a separate HTTPS hostname. Keep /healthz private. Proxy only /api/visit and /api/stats and overwrite X-Real-IP with the actual client address. Disable access logging, cap the body at 512 bytes and rate-limit requests. Test without recording synthetic traffic. Retain attribution to DB-IP on pages using DB-IP City Lite. Apply updates using a new verified database and retain the previous file until health checks pass.
6. Verify every source row, the sum, country and city breakdown and an isolated write using a temporary database. Test from the portfolio origin. Confirm that a rejected origin, DNT, GPC, a retried event and a disabled database do not inflate the count. Test from mainland China and an overseas connection. Do not count smoke-test requests as real visits.
7. Only after private and external tests pass, enable collection with a reviewed ATLAS_ACCEPT_VISITS=yes service drop-in. Change the single base URL in visitors.js to the verified HTTPS host, update the JS and CSS versions in both documents, and ship only the frontend files. Keep the static fallback current. Compare the served HTML and API with the expected counts. Re-export the legacy daily table after old tabs and caches settle and run the importer again to reconcile late arrivals. It updates absolute legacy values and preserves new AWS rows. Never add the snapshot on top of the live count. Do not migrate transient rate keys, salts or retry tokens.
8. For rollback switch only the counter URL back, bump asset versions and preserve both databases. Reconcile the AWS totals before a future switch. Use storage.py backup --out with fresh names for SQLite online backups and verify the integrity and restore path. Keep backups private and off the web root.

## Runtime

The public endpoints provide coarse totals. The current pilot does not infer unique people from historical views. The optional browser field is for consenting browsers only and is aggregated per UTC calendar month. Never join it to a location. New views carry a random retry ID. Raw IPs are used in memory to look up approximate locations and limit requests, never stored in the counter database. Old day-by-place aggregates are retained separately from new views.

## Private migration and verification

Use a complete export of the legacy daily table. Read it twice in full. Compare the two inspection digests, row counts, dates and visit totals before sending one copy over a private channel. An export can be an array of row objects in JSON or the original ZIP with its checksums. The importer uses only the JSON rows from the ZIP. Keep all export and backup paths outside the site, Git, logs and build jobs.

```sh
python3 server/reconcile.py inspect < "$FIRST_EXPORT"
python3 server/reconcile.py inspect < "$SECOND_EXPORT"
```

On the target, set EXPECT to the independently verified digest and EXPORT to the private input path. Run as the service account inside /opt/diga-map/server with ATLAS_GEO=/opt/diga-map/city.mmdb exported. Use a new, private backup location for each import. A digest mismatch rejects the import before writing. A missing legacy row or smaller count rolls back the entire import.

```sh
set -eu
umask 077
cd /opt/diga-map
test -f /var/lib/diga-map/views.db || PYTHONPATH=/opt/diga-map/deps /usr/bin/python3 -B -s -S storage.py init
work=$(mktemp -d /var/lib/diga-map/verification.XXXXXXXX)
PYTHONPATH=/opt/diga-map/deps /usr/bin/python3 -B -s -S reconcile.py import --expect "$EXPECT" --backup "$work/before.sqlite" < "$EXPORT"
PYTHONPATH=/opt/diga-map/deps /usr/bin/python3 -B -s -S preflight.py
PYTHONPATH=/opt/diga-map/deps /usr/bin/python3 -B -s -S storage.py backup --out "$work/after.sqlite"
ATLAS_DB="$work/after.sqlite" PYTHONPATH=/opt/diga-map/deps /usr/bin/python3 -B -s -S reconcile.py verify --expect "$EXPECT" < "$EXPORT"
```

The preflight checks permissions, geolocation using the local database, database integrity and a write that it rolls back. It creates no visits. Once the service is running, read the counter through its confirmed HTTPS origin, with COUNTER_ORIGIN set to that origin. Compare the complete public grouping against the live database.

```sh
curl --fail --silent --show-error --max-time 12 --proto '=https' \
  -H 'Origin: https://diga-deng.github.io' -D "$work/headers" \
  "$COUNTER_ORIGIN/api/stats" -o "$work/public.json"
grep -Eiq '^access-control-allow-origin:[[:space:]]*https://diga-deng[.]github[.]io[[:space:]]*$' "$work/headers"
PYTHONPATH=/opt/diga-map/deps /usr/bin/python3 -B -s -S reconcile.py verify --expect "$EXPECT" --public "$work/public.json" < "$EXPORT"
```

A new visit between the HTTP read and database comparison may cause a mismatch. Repeat the read and comparison. Investigate any persistent difference before changing the portfolio. Keep the source database and the new database intact.

## Regression tests

Run `python3 -m unittest discover -s server -v` from the repository root. The browser suite in `qa/test_map_browser.py` uses an isolated SQLite database and intercepts all browser traffic. It needs Python Playwright and CHROMIUM set to the Chrome or Chromium executable. The separate public checks only use GET. When refreshing the dated fallback, update the fixture totals and map expectations in the browser tests in the same change.
