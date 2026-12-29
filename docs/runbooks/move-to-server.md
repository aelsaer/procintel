# Moving ProcIntel from the PC to the `procintel` server

Written 29 December 2026. Nothing in this plan has been done yet. Each phase
starts only after the owner approves it.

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
| Document PDFs in two stopped drain containers | 39,016 files, about 18 GB | tar stream with `docker cp`, copied ahead of time |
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

1. **Code.** Recommended: add a read-only deploy key from the server to the
   GitHub repository, so the server can `git pull` future releases. The owner
   adds the key on GitHub. Alternative: send the code as a `git bundle` through
   Teleport.
2. **Folder** `~/procintel` on the server, no admin rights needed. Docker keeps
   its volumes in `/var/lib/docker` on the 688 GB disk.
3. **Secrets.** Copy `infra/docker/.env` with `tsh scp` and set its mode to 600.
   On the server, add:
   - `POSTGRES_PORT=127.0.0.1:5432`, `OPENSEARCH_PORT=127.0.0.1:9200`,
     `API_PORT=127.0.0.1:8000`, `WEB_PORT=127.0.0.1:3000`. Docker opens
     published ports past the Ubuntu firewall, so every port must listen on the
     server itself only. Keycloak, mailpit and the rest are already bound to
     127.0.0.1.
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
   - raw volume and the 11 raw drain containers, the same way with zstd
     compression.
   - Write down the time this starts. Phase 1 copies only what arrived after it.
6. **Check the copies.** Count the files on each side. For documents, check that
   every file's SHA-256 matches its name.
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

   Then check that every path in the database points to an existing file. The
   3 leftover test paths (two under `/home/projects/...`, one under
   `/tmp/pytest-…`) are reported, not guessed at.
7. Restore Keycloak, start OpenSearch, and rebuild the search index:
   `python -m services.search_index.cli reindex-all`.
8. Start the API, web, worker and maintenance. Check `/health/ready`.
9. **Open it from the PC** through a Teleport tunnel:

   ```
   tsh ssh -N -L 127.0.0.1:3000:127.0.0.1:3000 -L 127.0.0.1:8080:127.0.0.1:8080 andreas@procintel
   ```

   Then open http://localhost:3000. The ports stay the same because the
   Keycloak sign-in returns to `localhost:3000` and `localhost:8080`.
10. Sign in as ITML and compare the 20 recorded verdicts. Open a few documents
    that used to live only in the drain containers.
11. **Start the scheduler on the server.** From now on only the server crawls.
    Two schedulers would hit ΚΗΜΔΗΣ twice and the two databases would drift
    apart.

## Phase 2: after the move

1. Watch the first nightly cycle on the server through the new JSON logs
   (`docker logs procintel-scheduler`, see [logging-and-alerts.md](logging-and-alerts.md)).
2. Set up a nightly backup on the server: a user crontab running `pg_dump` into
   `~/procintel-backups`, keeping 7 days. No admin rights are needed.
3. Keep the PC's copy **stopped, not deleted**, for 7 days as a fallback.
4. After those 7 days, and only with the owner's approval:
   - remove the 13 drain containers and the old volumes on the PC;
   - compact Docker's disk file on C:.

   That frees well over 100 GB on C:.
5. Later, as a separate decision: a public HTTPS address using
   `docker-compose.production.yml`, which has Caddy, an external sign-in
   provider and no Keycloak or OpenSearch. Until then, access is through
   Teleport only.

## Rollback

Until Phase 2 step 4, the PC's containers, volumes and drain containers are
untouched. To roll back:

1. stop the server's scheduler;
2. start the PC's containers again.

Any data the server gathered in the meantime would be loaded again by the PC's
next cycle.

## Decisions the owner needs to make

1. Code: a GitHub deploy key (recommended) or a git bundle.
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
