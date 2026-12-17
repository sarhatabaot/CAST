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

## Quick start (deploy)

A server needs only `compose.yaml` and a `.env`: the code comes in the published image,
`ghcr.io/<owner>/cast`. No clone, no build.

```bash
mkdir cast && cd cast
curl -fsSLO https://raw.githubusercontent.com/erezimm/CAST/main/compose.yaml
curl -fsSL -o .env https://raw.githubusercontent.com/erezimm/CAST/main/.env.example
#    → set at minimum SECRET_KEY, ALLOWED_HOSTS and CAST_IMAGE, plus the service credentials

# compose.yaml mounts the LAST transients (/mnt/euclid/last/data/transients) and catsHTM
# (/mnt/euclid/catsHTM) read-only; change those two lines if yours are elsewhere.

sudo docker compose up -d
```

Then open **http://&lt;host&gt;:8000**. Migrations run first (the one-shot `migrate` service).

Host galaxies need a name lookup built once per install from the GLADE+ text file (6.4 GB):
`sudo docker compose run --rm download-large-files`, then
`sudo docker compose exec web uv run manage.py build_glade_names`. Or copy
`large_files/catalogs/glade_names.sqlite3` from another install.

**Versions.** Images are tagged `sha-<commit>` for every build, `<branch>` for the latest of a
branch, `latest` for the default branch, and `X.Y.Z` for release tags. Pin one in `.env`
(`CAST_IMAGE=ghcr.io/erezimm/cast:sha-1a2b3c4`, or `@sha256:<digest>`). To upgrade or roll back,
change it and run `sudo docker compose pull && sudo docker compose up -d`.

The project name is fixed (`name: cast`), so the volumes keep their names wherever the
directory is. **Never `docker compose down -v`**: the `media_data` volume holds the cutouts.

## Development

From a checkout, add `compose.dev.yaml`: it builds the image locally and mounts `./app` over it.
Put `COMPOSE_FILE=compose.yaml:compose.dev.yaml` in `.env`, then use `docker compose` as usual:

```bash
git clone https://github.com/erezimm/CAST.git && cd CAST
cp .env.example .env    # and add the COMPOSE_FILE line
sudo docker compose up -d --build
```

The image is built and tested by GitHub Actions (`.github/workflows/image.yml`) and published
on pushes to `main` and `docker-minimal`; pull requests are built and tested only.

## Services

| Service | Role |
|---|---|
| `web` | Django app via gunicorn (port 8000) |
| `worker` | django-tasks worker (`db_worker`) — drains deferred forced-photometry tasks |
| `redis` | cache backend + ingest lock/watermark |
| `scheduler` | ofelia cron (ingest, daily reconcile, hourly TNS names) |
| `migrate` | one-shot — applies DB migrations |
| `download-large-files` | on request (`setup` profile) — fetches the GLADE+ catalog |
| `collect-static` | development only — `collectstatic` for the mounted code (the image has its own) |

The Postgres `db` service is present but **commented out** (SQLite is the default) — see below to re-enable it.

## Configuration (`.env`)

**Core**
- `DEBUG` — `False` in production.
- `SECRET_KEY` — **required** (no default; the app fails to boot without it).
- `ALLOWED_HOSTS` — **required**, comma-separated.
- `CAST_VERSION` — CalVer `YYYY.MM.DD-N`, shown on the home page.
- `CAST_IMAGE` — the image to run (`ghcr.io/<owner>/cast:<tag>` or `@sha256:<digest>`).
- `HTTPS_HOST` — serve only at `https://<this name>`, behind a proxy that handles HTTPS and sets `X-Forwarded-Proto`; plain HTTP redirects there. Set `WEB_BIND=127.0.0.1` with it, so the proxy is the only way in.
- `COMPOSE_FILE=compose.yaml:compose.dev.yaml` — run from a checkout (development) instead of the published image.

**Database** (SQLite by default)
- `DB_ENGINE=django.db.backends.sqlite3`, `DB_DATABASE=/data/db.sqlite3` (the file lives in the mounted `./data` dir; WAL mode is enabled automatically).
- To use **Postgres** instead: set `DB_ENGINE=…postgresql` + `DB_USER/PASSWORD/DATABASE/HOST/PORT`, and uncomment the `db` service, its two `depends_on` references, and the `postgres_data` volume in `compose.yaml`.

**Cache** — `CACHE_BACKEND=django.core.cache.backends.redis.RedisCache`, `CACHE_LOCATION=redis://:<REDIS_PASSWORD>@redis:6379/0`, and `REDIS_PASSWORD` (must match `CACHE_LOCATION`). The ingest lock and watermark also live in this cache.

**Background tasks** — `TASKS_BACKEND=django_tasks.backends.database.DatabaseBackend` so forced photometry runs in the `worker` service. Leave blank to run tasks inline (dev; no worker needed).

**Alert source** — `ALERT_SOURCE=folder` (JSON files, the default) or `database` (euclid's `transients` database; needs `EUCLID_TRANSIENTS_RO_USERNAME` / `_PASSWORD`). To switch either way, edit `.env` and run `sudo docker compose up -d web`. Alerts are never ingested twice. Each alert is stored whole in CAST's database, so nothing needs the source afterwards. Cutouts need the transients mount in both modes.

**External data DBs (ClickHouse)** — `LAST_DB` (observed-fields plot) and `FORCED_PHOTOMETRY_DB` (FP tool), each a JSON object.

**External services** — TNS (`TNS_API_KEY`, `TNS_BOT_ID`, `TNS_BOT_NAME`, `TNS_API_LOOKUPS_ENABLED`, `TNS_TEST`), `ATLAS_API_TOKEN`, `LASAIR_API_KEY`, and Astro-COLIBRI (`ASTRO_COLIBRI_*`).

> ⚠️ `TNS_TEST` (default `True`) routes TNS submissions to the sandbox. Set it to `False` only when you intend to submit to the real TNS.

## Data & migrating from a legacy install

- The SQLite DB is `./data/db.sqlite3` (git-ignored). **Back it up before upgrades** — migrations rewrite it in place.
- Media (cutouts, data products) live in the `media_data` volume, served under `/data/…`.
- To import an existing **non-docker** CAST deployment — database, cutouts and uploads, with an Ansible playbook or by hand — follow **[importing-legacy-cast.md](importing-legacy-cast.md)**.

## Scheduled jobs (ofelia)

Configured on the `scheduler` service (server timezone, `Asia/Jerusalem`):

| Schedule | Job |
|---|---|
| every 5 min, `ALERT_SOURCE=folder` | `ingest_candidates --cutoff 1` — ingest new LAST alerts (lock-guarded, watermark-gated) |
| every minute, `ALERT_SOURCE=database` | `ingest_candidates --cutoff 30` — the same, from euclid's database, by filename |
| 07:00 | `ingest_candidates --cutoff 3 --full` — daily full ingest reconcile (ignores the watermark) |
| every 5 min | `plot_observed_fields` — draw the current night's observed-fields map |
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

`/health/` (JSON) answers 200 when CAST is working and 503 when not. It is open, and cached for a
minute. `/health/metrics` gives the same in Prometheus format, plus the counters below; it only
answers requests made directly to CAST (`http://127.0.0.1:8000/health/metrics` on the server), not
through the proxy. The checks:

| Check | Fails when |
|---|---|
| `database` | CAST's database doesn't answer |
| `scheduler` | no ingest run for 15 minutes |
| `worker` | tasks are waiting but the worker has done nothing for 45 minutes, or a task has been running for an hour |
| `ingest` | the alert source has alerts from the last 2 days, older than 15 minutes, that CAST doesn't |
| `archiver` | the alert folder has files that euclid's archiver hasn't put in its database (needs the alert database login) |

A night without alerts is not a failure: CAST is compared with its source, not with the clock.

The counters, which start again from 0 when Redis restarts:

| Metric | Counts |
|---|---|
| `cast_http_errors_total` | server errors (5xx), all pages |
| `cast_http_requests_total` | requests, by `view` and `status` (`2xx`, `4xx`, ...) |
| `cast_http_request_duration_seconds` | time to answer, by `view` (histogram) |
| `cast_tns_reports_total` | TNS reports, by `outcome`: `sent`, `refused` (by CAST), `rejected` (by TNS) or `failed` (an error on the way) |

`cast_tasks_failed` is the number of failed background tasks in the database. ATLAS and ZTF problems
are mostly logged without failing the task, so they don't show there.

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
- `plot_observed_fields [--night YYYY-MM-DD]` — draw the observed-fields map of the current (or given) night.
- `fill_alert_content` — fill in the content of alerts ingested before CAST stored it, which TNS reports need. Run once after upgrading, and after importing a legacy database.
- `regenerate_cutouts [--types ref,new,diff,ps1,sdss] [--limit N] [--dry-run]` — rebuild missing cutout files (`ref/new/diff` from the transients mount; `ps1/sdss` re-fetched from the web). Idempotent.

## Versioning

CAST uses CalVer **`YYYY.MM.DD-N`** via `CAST_VERSION` (build date + same-day build number), shown on the home page. Bump it per deploy:

```bash
sed -i "s/^CAST_VERSION=.*/CAST_VERSION=$(date +%Y.%m.%d)-0/" .env && sudo docker compose up -d
```

## Development notes

- `compose.dev.yaml` bind-mounts `./app` into the containers, so **restart `web` after any `.py` change** (`sudo docker compose restart web`). Template/CSS/JS edits show on the next request (no restart needed). Rebuild after changing dependencies.
- Static assets (Plotly, Alpine, favicon, logo) are self-hosted and served by whitenoise. The image collects them at build time; in development `collect-static` does it for the mounted code.

## Large-file bootstrap

The GLADE+ catalog, needed once to build the host-galaxy names, is fetched by the
`download-large-files` service, on request only:

```bash
sudo docker compose run --rm download-large-files
```

It follows `app/scripts/large_files_manifest.json` (in the image) and skips files that exist.
To use another manifest, mount it and set `LARGE_FILES_MANIFEST_PATH`.
