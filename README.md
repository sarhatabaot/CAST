# CAST: Candidate Alert System for Transients

**CAST** is a Target and Observation Manager (TOM) system designed to manage and follow up on astronomical transient candidates from the Large Array Survey Telescope (LAST; [Ofek et al. 2023](https://ui.adsabs.harvard.edu/abs/2023PASP..135f5001O/abstract)). It builds on the [TOM Toolkit](https://github.com/TOMToolkit/tom_base) and adds custom functionality such as a scanning page for the survey through the **Candidates** app.

> 📦 Migrating an existing (non-docker) CAST deployment onto this dockerized version? See [importing-legacy-cast.md](importing-legacy-cast.md).

---

## Overview

On top of the TOM Toolkit, CAST adds three apps:

- **Candidates** — the scanning page: ingestion of LAST alerts, coordinate-based clustering, cutouts, photometry (incl. ATLAS/ZTF forced photometry), host-galaxy association, and TNS / Astro-COLIBRI reporting.
- **LAST** — the observed-fields sky-coverage plot.
- **FP** — an on-demand forced-photometry tool.

It runs as a **Docker Compose** stack: a Django app served by **gunicorn**, a **Redis** cache, and an **ofelia** scheduler, backed by **SQLite** by default (Postgres optional).

## Requirements

- Docker and Docker Compose (v2)
- Read access to the LAST transients directory (mounted read-only into the `web` container)
- Credentials for the external services you plan to use: TNS, ATLAS, LASAIR, Astro-COLIBRI, and the LAST / forced-photometry ClickHouse databases

## Quick start

```bash
# 1. Clone
git clone https://github.com/erezimm/CAST.git && cd CAST

# 2. Configure environment (see "Configuration" below)
cp .env.example .env
#    → set at minimum SECRET_KEY and ALLOWED_HOSTS, plus DB + service credentials

# 3. Configure the large-file bootstrap (GLADE catalog, TNS catalog, sky fields)
cp large_files_manifest.example.json large_files_manifest.json
#    → adjust URLs / destination paths as needed

# 4. Point the transients mount at your data
#    docker-compose.yml → web service volumes:
#      - /mnt/euclid/last/data/transients:/transients:ro

# 5. Build and start
CAST_VERSION=$(date +%Y.%m.%d)-0 docker compose up -d --build
```

Then open **http://&lt;host&gt;:8000**.

Migrations and static collection run automatically (one-shot `migrate` and `collect-static` services) before `web` starts.

## Services

| Service | Role |
|---|---|
| `web` | Django app via gunicorn (port 8000) |
| `worker` | django-tasks worker (`db_worker`) — drains deferred forced-photometry tasks |
| `redis` | cache backend + ingest lock/watermark |
| `scheduler` | ofelia cron (5-min ingest; daily TNS download → full ingest → TNS match) |
| `migrate` | one-shot — applies DB migrations |
| `collect-static` | one-shot — `collectstatic` |
| `download-large-files` | one-shot — fetches catalogs/pickles per the manifest |

The Postgres `db` service is present but **commented out** (SQLite is the default) — see below to re-enable it.

## Configuration (`.env`)

**Core**
- `DEBUG` — `False` in production.
- `SECRET_KEY` — **required** (no default; the app fails to boot without it).
- `ALLOWED_HOSTS` — **required**, comma-separated.
- `CAST_VERSION` — CalVer `YYYY.MM.DD-N`, shown on the home page.

**Database** (SQLite by default)
- `DB_ENGINE=django.db.backends.sqlite3`, `DB_DATABASE=/data/db.sqlite3` (the file lives in the mounted `./data` dir; WAL mode is enabled automatically).
- To use **Postgres** instead: set `DB_ENGINE=…postgresql` + `DB_USER/PASSWORD/DATABASE/HOST/PORT`, and uncomment the `db` service, its two `depends_on` references, and the `postgres_data` volume in `docker-compose.yml`.

**Cache** — `CACHE_BACKEND=django.core.cache.backends.redis.RedisCache`, `CACHE_LOCATION=redis://:<REDIS_PASSWORD>@redis:6379/0`, and `REDIS_PASSWORD` (must match `CACHE_LOCATION`). The ingest lock and watermark also live in this cache.

**Background tasks** — `TASKS_BACKEND=django_tasks.backends.database.DatabaseBackend` so forced photometry runs in the `worker` service. Leave blank to run tasks inline (dev; no worker needed).

**Alert source** — `ALERT_SOURCE=folder` (JSON files, the default) or `database` (euclid's `transients` database; needs `EUCLID_TRANSIENTS_RO_USERNAME` / `_PASSWORD`). To switch either way, edit `.env` and run `sudo docker compose up -d web`. Alerts are never ingested twice. Cutouts need the transients mount in both modes.

**External data DBs (ClickHouse)** — `LAST_DB` (observed-fields plot) and `FORCED_PHOTOMETRY_DB` (FP tool), each a JSON object.

**External services** — TNS (`TNS_API_KEY`, `TNS_BOT_ID`, `TNS_BOT_NAME`, `TNS_API_LOOKUPS_ENABLED`, `TNS_TEST`), `ATLAS_API_TOKEN`, `LASAIR_API_KEY`, and Astro-COLIBRI (`ASTRO_COLIBRI_*`).

> ⚠️ `TNS_TEST` (default `True`) routes TNS submissions to the sandbox. Set it to `False` only when you intend to submit to the real TNS.

## Data & migrating from a legacy install

- The SQLite DB is `./data/db.sqlite3` (git-ignored). **Back it up before upgrades** — migrations rewrite it in place.
- Media (cutouts, data products) live in the `media_data` volume, served under `/data/…`.
- To import an existing **non-docker** CAST deployment — DB snapshot, migration-history reconciliation, the SQLite switch, and cutout regeneration — follow **[importing-legacy-cast.md](importing-legacy-cast.md)**.

## Scheduled jobs (ofelia)

Configured on the `scheduler` service (server timezone, `Asia/Jerusalem`):

| Schedule | Job |
|---|---|
| every 5 min, `ALERT_SOURCE=folder` | `ingest_candidates --cutoff 1` — ingest new LAST alerts (lock-guarded, watermark-gated) |
| every minute, `ALERT_SOURCE=database` | `ingest_candidates --cutoff 30` — the same, from euclid's database, by filename |
| 07:00 | `ingest_candidates --cutoff 3 --full` — daily full ingest reconcile (ignores the watermark) |
| hourly, at :20 | `sync_tns_names` — name candidates from the TNS mirror (off until `TNS_MIRROR_HOST` is set) |

## Background tasks (forced photometry)

ATLAS/ZTF forced photometry is a slow, rate-limited submit-and-poll (10–20 min per
candidate), so it does **not** run inside ingest. Instead ingest creates the candidate
+ cutouts (fast) and **enqueues** a `run_forced_photometry` task; the `worker` service
(`db_worker`) drains the queue serially at its own pace. This keeps the 5-minute ingest
from holding its lock while photometry trickles in later.

- Requires `TASKS_BACKEND=django_tasks.backends.database.DatabaseBackend` (see Configuration) and the `worker` service running.
- To fetch FP for candidates ingested **before** the worker existed, backfill them:
  ```bash
  sudo docker compose exec web uv run manage.py backfill_forced_photometry --limit 50 --dry-run
  sudo docker compose exec web uv run manage.py backfill_forced_photometry --limit 50
  sudo docker compose logs -f worker    # watch it drain
  ```

## Health checks

`/health/` (JSON) answers 200 when CAST is working and 503 when not; `/health/metrics` gives the
same in Prometheus format. Both are open, and cached for a minute. The checks:

| Check | Fails when |
|---|---|
| `database` | CAST's database doesn't answer |
| `scheduler` | no ingest run for 15 minutes |
| `worker` | tasks are waiting but the worker has done nothing for 45 minutes, or a task has been running for an hour |
| `ingest` | the alert source has alerts from the last 2 days, older than 15 minutes, that CAST doesn't |
| `archiver` | the alert folder has files that euclid's archiver hasn't put in its database (needs the alert database login) |

A night without alerts is not a failure: CAST is compared with its source, not with the clock.

## Management commands

Run inside the running web container:

```bash
sudo docker compose exec web uv run manage.py <command>
```

- `ingest_candidates [--cutoff N] [--full] [--settle-seconds S]` — ingest LAST alert JSON from the transients dir. Runs every 5 min under a Redis lock (overlapping runs no-op) and a filesystem mtime watermark (skips the DB scan when nothing new landed); `--settle-seconds` (default 60) ignores files still being written. Forced photometry is enqueued to the `worker`, not run inline. `--full` ignores the watermark (the daily reconcile).
- `requeue_interrupted_tasks` — put tasks left RUNNING (worker stopped mid-task) back in the queue. The worker runs it on every start.
- `backfill_forced_photometry [--limit N] [--dry-run]` — enqueue ATLAS/ZTF forced-photometry tasks for candidates that don't have ATLAS photometry yet.
- `build_glade_names [SOURCE]` — build the host-galaxy name lookup from the GLADE+ text file. Needed once per install; until then hosts show as `PGC n` / `GLADE+ n`. Positions and distances come from catsHTM (`/mnt/euclid/catsHTM`).
- `backfill_host_galaxies [--dry-run]` — find hosts for candidates without one, and fill in or label (photometric or not) the redshifts of the rest. Run after importing a legacy database.
- `sync_tns_names [--dry-run] [--compare] [--limit N]` — name unnamed candidates from the TNS mirror (`TNS_MIRROR_*` in `.env`). `--compare` also checks existing names against it, writing nothing.
- `regenerate_cutouts [--types ref,new,diff,ps1,sdss] [--limit N] [--dry-run]` — rebuild missing cutout files (`ref/new/diff` from the transients mount; `ps1/sdss` re-fetched from the web). Idempotent.

## Versioning

CAST uses CalVer **`YYYY.MM.DD-N`** via `CAST_VERSION` (build date + same-day build number), shown on the home page. Bump it per deploy:

```bash
CAST_VERSION=$(date +%Y.%m.%d)-0 sudo docker compose up -d
```

## Development notes

- The stack bind-mounts `./app` into the containers, so **restart `web` after any `.py` change** (`sudo docker compose restart web`). Template/CSS/JS edits show on the next request (no restart needed).
- Static assets (Plotly, Alpine, favicon, logo) are self-hosted and served by whitenoise; `collect-static` regenerates the hashed manifest on each build.

## Large-file bootstrap

Large reference files (GLADE catalog, LAST sky-fields pickle, TNS catalog) are fetched by the one-shot `download-large-files` service before the app starts.

1. Copy `large_files_manifest.example.json` → `large_files_manifest.json`.
2. Replace placeholder URLs, headers, and destination paths with your real sources.
3. `docker compose up` runs the download (existing files are skipped by default).
