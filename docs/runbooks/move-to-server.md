# Moving ProcIntel from the PC to the `procintel` server

Written 29 December 2026. Each phase starts only after the owner approves it.
Phase 0 (preparation) was approved and carried out on 29 December 2026, except
step 7, which is done just before the switch-over. Phase 1 has not started.

## Where things stand

| | PC (today) | Server `procintel` |
|---|---|---|
| Reached through | localhost | Teleport: `tsh ssh andreas@procintel` |
| System | Windows + WSL + Docker Desktop | Ubuntu 26.04, 8 cores, 19 GB memory, 688 GB disk |
| Docker | Docker Desktop | Docker 29.10.2 with compose, starts at boot |
| Free disk | **C: has 6.2 GB free (100% full)** | 642 GB free |
| Firewall | Windows | ufw on; nothing listening |
| Upload speed PC → server | measured 9.4 MB/s through Teleport | |

The low free space on C: matters. Docker and WSL keep their disks on C:, and a
full C: crashes them with I/O errors. Every copy in this plan therefore streams
straight from Docker to the server and never stages a file on the PC.

## What has to move

| What | Size | How |
|---|---|---|
| Database `procintel_candidate_20260807` | 46 GB on disk. The 16 Dec dump was 2.7 GB, so today's is about 3–5 GB | `pg_dump` streamed to the server, then restored there |
| Database roles and passwords | tiny | `pg_dumpall --globals-only` |
| Keycloak database (logins) | small | `pg_dump` of keycloak-postgres |
| Document PDFs in the documents volume | 31,373 files, about 16–23 GB | tar stream, copied ahead of time |
| Document PDFs in seven stopped drain containers | 39,016 files, about 18 GB (most of them in two containers) | tar stream with `docker cp`, copied ahead of time |
| Raw source files in the raw volume | about 3.5 million files, about 18 GB (about 4 GB compressed) | tar + zstd stream, copied ahead of time |
| Raw source files in 11 stopped drain containers | 121,974 files, a few GB | tar stream with `docker cp` |
| Search index (OpenSearch) | 1.4 GB | rebuilt on the server from the database, not copied |
| Secrets file `infra/docker/.env` | tiny | `tsh scp`, mode 600 |
| Code | | from GitHub, branch `bid-intelligence-dec-2026` |

## Send the documents or download them again?

**Send them.** Every document records the address it came from, and a sample
of 6 old ΚΗΜΔΗΣ files from July downloaded fine from the server. Downloading
again is still the worse option:

- 70,392 downloads at ΚΗΜΔΗΣ's limit of 210 requests a minute, which is shared
  with the nightly crawl, take 6–12 hours. ΚΗΜΔΗΣ was already returning HTTP 502
  on 28 Dec.
- Older files can disappear from the source. The copies we hold are the
  evidence the verdicts cite.
- The 3.5 million raw source files cannot realistically be fetched again, so a
  copy is needed anyway.
- Sending about 40 GB of PDFs takes about 75 minutes. It can happen while the PC
  keeps running, because a file never changes once stored: each one is named by
  its SHA-256 hash.

A document is downloaded again only if it is missing after the copy or its hash
does not match. The copy also fixes the 39,016 documents that today exist only
inside stopped containers: on the server they go into the documents volume, and
their database paths are rewritten.

## Phase 0: prepare (the PC keeps running)

1. **Code.** Done on 29 Dec as a `git bundle` sent through Teleport, cloned
   into `~/procintel` at a7edb3a. Updates can come the same way: send a new
   bundle, then `git fetch ~/procintel.bundle`. Alternatively, add a read-only
   deploy key from the server to the GitHub repository, so the server can
   `git pull`. The owner would add that key on GitHub.
2. **Folder** `~/procintel` on the server, no admin rights needed. Docker keeps
   its volumes in `/var/lib/docker` on the 688 GB disk.
3. **Secrets.** Copy `infra/docker/.env` with `tsh scp` and set its mode to 600.
   On the server, add:
   - `COMPOSE_FILE=docker-compose.yml:docker-compose.server.yml`. The overlay
     binds Postgres, OpenSearch, the API and the web app to 127.0.0.1. Docker
     opens published ports past the Ubuntu firewall, so every port must listen
     on the server itself only. Keycloak and mailpit are already bound to
     127.0.0.1. Don't put `127.0.0.1:` into `WEB_PORT`: it is also part of the
     sign-in return address.
   - `PROCINTEL_OPS_ALERT_EMAIL` and the SMTP settings, once the owner chooses
     an address and a mail server.
4. **Build the images** on the server with `docker compose build`, about 20–30
   minutes. The server downloads base images from the internet.
5. **Pre-copy the files** while the PC keeps running (about 2–3 hours, no
   downtime):
   - documents volume:
     `docker run --rm -v docker_procintel_document_data:/d … tar -C /d -cf - . | tsh ssh andreas@procintel 'tar -x …'`;
   - the two document drain containers:
     `docker cp procintel-khmdhs-doc-drain-v1:/app/data/documents - | tsh ssh … 'tar -x …'`,
     and the same for `-v2`;
   - five more containers also hold documents in `/app/data/documents`:
     `procintel-diavgeia-drain-v1` (136, found only there) and
     `procintel-v7-khmdhs-drain-v3`…`v6` (2,164, copies of files already
     sent). Copy them with `--skip-old-files`;
   - raw volume and the 11 raw drain containers, the same way with zstd
     compression.
   - Write down the time this starts. Phase 1 copies only what arrived after it.
6. **Check the copies.** Fingerprint every file on the server, compare each
   SHA-256 with its name, and check that every document and source record in
   the database has its file. Run long checks on the server with
   `setsid nohup`, because a Teleport session times out.

   Done on 29 Dec 2026: 70,391 of 70,392 documents are present and correct.
   - Two were 0-byte files on the PC since 25 Dec (the disk was full). They were
     downloaded again on the server, and both hashes match the database.
   - The two under `/home/projects/...` were copied to the normal
     `xx/<sha256>.pdf` place.
   - One `/tmp/pytest-…` leftover from July (678 bytes) no longer exists.

   Raw files: 3,657,114 of the 3,657,137 database file records have their file
   on the server, and their SHA-256 matches the database.
   - 64 are 0-byte files and 23 are missing. They are the same on the PC, so
     they were lost to the full disk before the copy, not in it. Almost all
     are ΚΗΜΔΗΣ payment payloads from 19 Dec; the parsed records are in the
     database.
   - The server also holds 223,658 raw files the database doesn't refer to,
     and 54 provider-limit state files.
7. **Record 20 verdicts** for ITML tenders on the PC, to compare after the move.

## Phase 1: switch over (ProcIntel down for about 3 hours)

Start in the morning, after the 02:30 nightly cycle has finished. Never stop
the scheduler in the middle of a cycle.

1. Stop the scheduler, worker, maintenance, API and web on the PC. Postgres
   stays up for the dump.
2. Stream the dumps to the server and compare checksums on both ends:
   - `docker exec docker-postgres-1 pg_dump -Fc … procintel_candidate_20260807 | tsh ssh … 'cat > ~/procintel-move/live.dump'`
   - the roles (`pg_dumpall --globals-only`) and the Keycloak database.
3. Copy the files added since the start of the Phase 0 copy. The list comes
   from the database: documents and source records created after that time.
4. Restore on the server:
   1. start postgres and keycloak-postgres;
   2. create the roles;
   3. `pg_restore -j 6`;
   4. apply migrations 77–79, which add the decision desk;
   5. refresh the marts.
5. Compare the row counts of the main tables with the PC: acts, documents,
   source records, tenants, workspaces, verdicts, readings.
6. **Rewrite the file paths**:
   - `data/documents/…` → `/var/lib/procintel/documents/…`;
   - relative `raw/…` → `/var/lib/procintel/raw/…`.

   - the two `/home/projects/…` documents → `/var/lib/procintel/documents/xx/<sha256>.pdf`
     (the files are already there).

   Then check that every path in the database points to an existing file. The
   one `/tmp/pytest-…` leftover is reported, not guessed at.
7. Restore Keycloak, start OpenSearch, and rebuild the search index:
   `python -m services.search_index.cli reindex-all`.
8. Start the API, web, worker and maintenance. Check `/health/ready`.
9. **Open it from the PC** through a Teleport tunnel:

   ```
   tsh ssh -N -L 127.0.0.1:3000:127.0.0.1:3000 -L 127.0.0.1:8081:127.0.0.1:8081 andreas@procintel
   ```

   Then open http://localhost:3000. The ports stay the same because the
   Keycloak sign-in returns to `localhost:3000` and `localhost:8081`
   (`KEYCLOAK_PORT`). Stop the PC's web and Keycloak first, because they use the
   same ports.
10. Sign in as ITML and compare the 20 recorded verdicts. Open a few documents
    that used to live only in the drain containers.
11. **Start the scheduler on the server.** From now on only the server crawls.
    Two schedulers would hit ΚΗΜΔΗΣ twice and the two databases would drift
    apart.

## Phase 2: after the move

1. Watch the first nightly cycle on the server through the new JSON logs
   (`docker logs procintel-scheduler`, see [logging-and-alerts.md](logging-and-alerts.md)).
2. **Nightly backup (set up 30 Dec 2026).** The scripts are in
   [infra/server](../../infra/server); the installed copies are in
   `~/procintel-ops/` on the server, run from the `andreas` crontab:
   - `backup.sh` at 00:30 Athens (22:30 UTC): roles, the live database and
     Keycloak's database into `~/procintel-backups/<UTC time>/`, with a
     checksum file. It checks that each dump lists the key tables, keeps the
     newest 7 and writes `LAST_OK` or `LAST_FAILED`. The first one took 29
     minutes and is 9.5 GB.
   - `restore_check.sh` on the 2nd of each month at 22:00 Athens: restores the
     latest backup into a scratch database, `procintel_restore_check`, compares
     row counts with the live database, writes `RESTORE_OK` or
     `RESTORE_FAILED`, and drops the scratch database.

   Check with `tail ~/procintel-backups/backup.log ~/procintel-backups/restore_check.log`.
   The copies are on the server's own disk: they cover mistakes and a damaged
   database, not losing the server. A copy off the server needs a target that
   the owner or the admin chooses. Document files and raw source files are not
   in the database and not in this backup.

   To restore after a mistake (owner approval needed; stop the app services
   first): `createdb` a new database, `pg_restore -j 4` the `procintel.dump`
   into it, check it, then point `DATABASE_URL` at it, as the move did.

   The first restore check (30 Dec) restored every table, but `pg_restore`
   reported 12 errors: it could not refresh 11 summary views (the marts, such
   as `market_value_metrics` and `cycle_time_metrics`). It refreshes them
   with an empty `search_path`, and the data-quality function they call names
   `procurement_acts` without a schema. After a real restore, refresh the
   marts once before opening the app (the nightly update also does it). The
   lasting fix is a `SET search_path` on that function, in a migration.
3. Keep the PC's copy **stopped, not deleted**, for 7 days as a fallback.
4. After those 7 days, and only with the owner's approval:
   - remove the 13 drain containers and the old volumes on the PC;
   - compact Docker's disk file on C:.

   That frees well over 100 GB on C:.
5. Later, as a separate decision: a public HTTPS address using
   `docker-compose.production.yml`, which has Caddy, an external sign-in
   provider and no Keycloak or OpenSearch. Until then, access is through
   Teleport only.

## Deploying a new version (since 31 Dec 2026)

One command builds every app image from one commit, recreates every app
service and confirms that each one runs that commit (plan item 0.4). On the
server:

1. Send the code as a git bundle and fast-forward the checkout:
   `git fetch ~/procintel-move/<name>.bundle bid-intelligence-dec-2026:refs/remotes/bundle/bid-intelligence-dec-2026`,
   then `git merge --ff-only refs/remotes/bundle/bid-intelligence-dec-2026`.
2. Run `infra/server/deploy.sh`. It stops, before changing anything, when:
   - the checkout has local changes;
   - the nightly cycle runs (the scheduler keeps
     `/tmp/procintel-nightly-running` inside its container while it does);
   - a migration in `db/migrations` is not applied yet. Applying migrations
     to the live database needs the owner's approval; then run
     `infra/server/deploy.sh --apply-migrations`, which applies each one in
     its own transaction (waiting at most 30 s for a lock) before building.
3. The command tags the running images `<image>:before-<commit>`, builds
   `api`, `web`, `job-worker`, `ingestion-scheduler` and
   `platform-maintenance` with `PROCINTEL_COMMIT`, recreates them, and waits
   (up to 4 minutes) until the API's and the web's `/health` and the
   `service_versions` rows of the other three show the commit. It exits 1 and
   names the service that is behind otherwise. The build log is in
   `~/procintel-deploys/`. It prints the rollback commands at the end
   (code only; a migration stays).

`infra/server/deploy.sh --check` only confirms, changing nothing.

Afterwards the maintenance service compares the versions every 5 minutes and
sends an operator alert when they still disagree on two checks in a row (a
service rebuilt by hand shows up as `unknown`). A row belongs to the service's
last start; a service removed for good leaves its row behind, to delete by
hand.

The first deploy with this command came from images without the marker, so
that one time the scheduler's idle state was checked by hand.

## Rollback

Until Phase 2 step 4, the PC's containers, volumes and drain containers are
untouched. To roll back:

1. stop the server's scheduler;
2. start the PC's containers again.

Any data the server gathered in the meantime would be loaded again by the PC's
next cycle.

## Decisions the owner needs to make

1. Code updates: keep sending git bundles (in use now), or add a GitHub
   deploy key.
2. When to stop the PC for about 3 hours (a morning after the nightly cycle).
3. The address and mail server for operator alerts. Without them, alerts are
   only logged.
4. Teleport-only access (recommended for now) or, later, a public address.

## What the server runs

The same `infra/docker/docker-compose.yml` as the PC, with ports bound to
127.0.0.1. That means the same services: Postgres, OpenSearch, Keycloak, API,
web, worker, maintenance, scheduler and mailpit. The code is the
`bid-intelligence-dec-2026` branch at the commit approved for release. It
includes the 27 Dec decision desk (migrations 77–79) and the logging fix.
