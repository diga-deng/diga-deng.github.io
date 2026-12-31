# Portfolio visitor counter

This directory is a staging source tree. Do not publish it in the Pages root or put a database, IP data, credentials, daily exports or logs into Git.

## Cutover

1. Check available memory, disk, installed proxy, TLS hostname, and whether the loopback port in the example is free. Keep the dispatch service, firewall, and existing virtual hosts unchanged. Use a separate low-privilege service and a new HTTPS host with the current reverse proxy.
2. Install Python 3.10+ in a dedicated virtual environment under /opt/diga-map/venv. Install gunicorn and maxminddb there. Install the reviewed Python files in /opt/diga-map, owned by root. Keep /var/lib/diga-map owned by the unprivileged service user with mode 0700.
3. Install the current [DB-IP City Lite MMDB](https://db-ip.com/db/download/ip-to-city-lite) under /var/lib/diga-map/city.mmdb. Verify the provider checksum and validate sample lookups before replacing the file. On refresh keep the previous database until the service restarts and the readiness check passes. The dataset is updated monthly. Retain attribution on both pages that display these data.
4. Run storage.py init as the service user. Re-read all pages of the owner's daily export twice and compare. Preserve all eight fields, including the original place key and null coordinates. Before any cutover, keep an independent private copy. Run the import as the same user, streaming a complete JSON array of row objects through stdin with the exact row count and sum. The example below matches the initial snapshot. Each invocation needs a fresh backup filename. The source service stays intact.

```sh
umask 077
/opt/diga-map/venv/bin/python /opt/diga-map/storage.py import \
  --rows 89 --views 289 --out /var/lib/diga-map/pre-import-01.sqlite
/opt/diga-map/venv/bin/python /opt/diga-map/storage.py check
```

5. Use the supplied unit as a starting point. Accept only HTTPS through the existing reverse proxy. Route /api/visit and /api/stats to loopback. Overwrite X-Real-IP with the actual connection address, never a client-supplied forwarding header. Disable access logging for this host, cap the body at 512 bytes and apply request limits. Keep /healthz internal. Validate proxy configuration before graceful reload.
6. Verify every source row, the sum, country and city breakdown and an isolated write using a temporary database. Test from the portfolio origin. Confirm that a rejected origin, DNT, GPC, a retried event and a disabled database do not inflate the count. Test from mainland China and an overseas connection. Do not count smoke-test requests as real visits.
7. Change the single base URL in visitors.js to the verified HTTPS host, update the JS and CSS versions in both documents, and ship only the frontend files. Keep the static fallback current. Compare the served HTML and API with the expected counts. Re-export the legacy daily table after old tabs and caches settle and run the importer again to reconcile late arrivals. It updates absolute legacy values and preserves new AWS rows. Never add the snapshot on top of the live count. Do not migrate transient rate keys, salts or retry tokens.
8. For rollback switch only the counter URL back, bump asset versions and preserve both databases. Reconcile the AWS totals before a future switch. Use storage.py backup --out with fresh names for SQLite online backups and verify the integrity and restore path. Keep backups private and off the web root.

## Runtime

The public endpoints provide coarse totals. The current pilot does not infer unique people from historical views. The optional browser field is for consenting browsers only and is aggregated per UTC calendar month. Never join it to a location. New views carry a random retry ID. Raw IPs are used in memory to look up approximate locations and limit requests, never stored in the counter database. Old day-by-place aggregates are retained separately from new views.

```ini
[Unit]
Description=Portfolio visitor counter
After=network.target

[Service]
User=diga-map
Group=diga-map
WorkingDirectory=/opt/diga-map
StateDirectory=diga-map
StateDirectoryMode=0700
UMask=0077
ExecStart=/opt/diga-map/venv/bin/gunicorn --bind 127.0.0.1:18437 --workers 1 --threads 3 --timeout 15 app:application
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
PrivateDevices=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
CapabilityBoundingSet=

[Install]
WantedBy=multi-user.target
```
