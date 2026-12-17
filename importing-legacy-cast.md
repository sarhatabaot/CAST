# Importing a legacy CAST installation into the dockerized CAST

Runbook for migrating an **old (non-docker) CAST** deployment onto **this
dockerized version**. The legacy install kept everything in-tree (SQLite DB +
media files under the project dir); the dockerized version runs the same Django
app but on SQLite in a mounted `data/` dir with media in a `media_data` volume.

"Importing" = bringing two things across: the **database** and the **media tree**
(cutouts). They are a pair — the DB stores *relative* file paths; the media files
hold the bytes. Bring only the DB and every cutout is a broken link.

The legacy database **replaces** the one here. Never merge the two: their ids differ.

## The playbook

[deploy/import-legacy.yml](deploy/import-legacy.yml) does steps 1 and 4–6 below. Run it on the
CAST host, from this checkout. It needs `ansible` and `rsync` here, Python 3 on both hosts, and
SSH access to the legacy host (key or password) as a user that can read its database and media.

```bash
cp deploy/inventory.example.ini deploy/inventory.ini   # then fill in the host, user and path

ssh <user>@<legacy host> true      # once, to accept its host key
# Only without an SSH key:
read -rsp 'Legacy SSH password: ' LEGACY_SSH_PASSWORD && export LEGACY_SSH_PASSWORD

# Rehearsal: the legacy CAST keeps running
ansible-playbook -i deploy/inventory.ini -K deploy/import-legacy.yml
# Final: also stops the legacy CAST first (set legacy_stop_commands in inventory.ini)
ansible-playbook -i deploy/inventory.ini -K deploy/import-legacy.yml -e cutover=true

# Or from a copy of the legacy database that is already here; needs no access to the legacy host
ansible-playbook -i deploy/inventory.ini -K deploy/import-legacy.yml -e legacy_db=deploy/db.sqlite3
```

> **Every run replaces the database here**, rehearsals included. Until the cutover, whatever
> people enter in this CAST is lost at the next import.

- It stops before changing anything if the legacy database has `candidates` migrations that
  this repo doesn't (step 2).
- It migrates a *copy* while CAST is still running, and checks that no rows were lost. CAST is
  down only for the swap. If CAST then fails to start, the previous database is restored.
- Each run keeps its files in `~/cast-import/<time>/`: `snapshot.sqlite3` (legacy),
  `backup.sqlite3` (the database it replaced) and `local-only.csv` (marks, comments, TNS names
  and accounts that were only here, to re-enter by hand if they matter). The databases contain
  password hashes: delete them when no longer needed.
- `legacy_db` brings no media: missing ref/new/diff cutouts are regenerated from the transients
  mount, but PS1/SDSS ones need the optional command in step 6, and uploaded files are missing.
  The file itself is never written to.
- Options: `-e copy_media=false` (skip cutouts and uploads), `-e cast_version=2026.12.17-0`,
  `-e import_dir=/path` (needs room for the database three times, and all the media).

**By hand, after the final run:**

- [ ] Go through the checklist in step 8.
- [ ] Redirect the old address to the new one.
- [ ] Make sure only one instance can send TNS and Astro-COLIBRI reports.
- [ ] Keep the legacy CAST stopped but intact for a few weeks, as a way back.

The rest of this page is the same by hand, and explains why.

---

## 0. Prerequisites

- This repo checked out, with a working `.env`; Docker + Docker Compose (commands below use
  `sudo docker …`).
- The legacy **`db.sqlite3`** and **media directory** (`<legacy>/data/`). If the media is gone,
  most cutouts can be regenerated (step 6).
- The transients mount (`/mnt/euclid/last/data/transients`), for cutouts, and catsHTM
  (`/mnt/euclid/catsHTM`), for host galaxies.
- `glade_names.sqlite3`, built once per install: see the README.

---

## 1. Snapshot the legacy database

Do **not** `cp` a database that is being written to: the copy can be torn, and a WAL-mode
database also needs its `-wal`/`-shm` files. Take a consistent snapshot instead:

```bash
sqlite3 /path/to/legacy/db.sqlite3 ".backup /tmp/cast_snapshot.sqlite3"
```

For the final import, stop the legacy web app and ingest cron first, so nothing is entered after
the snapshot. Keep the snapshot: migrations rewrite the file they run on.

---

## 2. Reconcile migration history

**Why this step exists:** the legacy DB's `candidates` migration history and this
repo's can diverge. In our case the original dev repo stopped at `0021`; the live
DB had gone on to `0022–0027` (incremental single-field migrations that were never
committed); and this branch had independently written a *squashed* `0022` plus a
new data migration. Same final schema, incompatible bookkeeping → a naive `migrate`
tries to re-add existing columns and fails with `duplicate column name`.

**How it was resolved in this repo (already done on `docker-minimal`):**

- Added the dev's real `0022`–`0027` verbatim (they match the live DB's names):
  ```
  0022_candidate_dist_mpc_candidate_host_galaxy
  0023_candidate_redshift
  0024_candidate_too_name
  0025_candidate_classification
  0026_candidate_reported_to_astro_colibri
  0027_candidate_marked_for_followup
  ```
- Removed the squashed `0022_candidate_too_name_candidate_classification_and_more`.
- Renumbered the target-comments data migration `0023 → 0028`, depending on `0027`.
- Added `0029` with the `AlterField`s that widen `name`/`filename`/`reference` to
  `max_length=150` (the live `candidatealert.filename` reaches 133 chars, so 150 is
  required — the dev's model at 100 under-declares reality).

**If you hit this again with a *different* legacy DB:** compare applied migrations to
the files on disk, and make the on-disk history a **prefix-match** of what the DB has
already applied, appending only new migrations:
```bash
# applied in the DB:
sqlite3 legacy.sqlite3 "select app,name from django_migrations where app='candidates' order by id"
# files on disk:
ls app/candidates/migrations
```
Confirm the graph is clean before deploying:
```bash
# from app/, offline (no DB writes):
DB_ENGINE=django.db.backends.sqlite3 DB_DATABASE=/tmp/throwaway.sqlite3 \
  .venv/bin/python manage.py makemigrations candidates --check --dry-run
# -> "No changes detected in app 'candidates'"
```

**What `migrate` will do against the live DB:** `candidates 0001–0027` are already
applied (names match — no fakes), so it applies only `0028` onwards, **plus** the
third-party framework catch-up (this branch pins newer `tomtoolkit`, so e.g.
`tom_targets 0022–0030` run against your data). That's expected — run it on the
copy first.

---

## 3. Switch the app to SQLite (already configured here)

`.env`:
```
DB_ENGINE=django.db.backends.sqlite3
DB_DATABASE=/data/db.sqlite3
# (the Postgres DB_* lines are commented out, kept for easy revert)
```

`compose.yaml`:
- `web` and `migrate` mount `./data:/data` (the DB lives at `data/db.sqlite3`).
- The Postgres `db` service, its two `depends_on` refs, and the `postgres_data`
  volume are **commented out** (not deleted) — uncomment all of them + swap the
  `.env` DB_* lines to switch back to Postgres.

> Note: `MEDIA_ROOT=/app/data` (the `media_data` volume) is unrelated to the SQLite
> mount at `/data` — one is the media dir, the other the DB file.

---

## 4. Replace the DB

Stop CAST, and back up what is there. **Never `down -v`**: it deletes the cutouts.

```bash
sudo docker compose down
sudo sqlite3 data/db.sqlite3 ".backup $HOME/cast_before_import.sqlite3"
sudo rm -f data/db.sqlite3 data/db.sqlite3-wal data/db.sqlite3-shm
sudo cp /tmp/cast_snapshot.sqlite3 data/db.sqlite3     # git-ignored (data/ + *.sqlite3)
```

A `-wal` file left from the old database can corrupt the new one, hence the `rm`.

---

## 5. Deploy & migrate

```bash
sudo docker compose up -d --build      # --build matters only with compose.dev.yaml
sudo docker compose logs migrate
```

The `migrate` service runs first, then `web` comes up. **If it fails,** repeat step 4 (without
the backup line) with the snapshot, or with your backup to go back.

---

## 6. Restore the media, and catch up

The database points at files under `MEDIA_ROOT` (the `media_data` volume): cutouts in
`candidates/`, and files uploaded for targets. Copy the legacy tree into it:

```bash
sudo docker cp /path/to/legacy/data/. cast-web:/app/data/
```

Then fill the gaps. All are safe to rerun:

```bash
sudo docker compose exec web uv run manage.py fill_alert_content       # from the alert source; TNS reports need it
sudo docker compose exec web uv run manage.py regenerate_cutouts       # ref/new/diff, from the mount
sudo docker compose exec web uv run manage.py backfill_host_galaxies
sudo docker compose exec web uv run manage.py sync_tns_names
# Optional, slow and rate-limited: ps1/sdss from the web
sudo docker compose exec -d web uv run manage.py regenerate_cutouts --types ps1,sdss
```

Alerts newer than the snapshot: with `ALERT_SOURCE=database` the scheduled ingest picks up the
last 30 days by itself. With `ALERT_SOURCE=folder`, or after a longer gap, run
`ingest_candidates --cutoff <days> --full`.

---

## 7. Versioning

CAST uses **CalVer `YYYY.MM.DD-N`** (build date + same-day build number), exposed by
`CAST_VERSION` and shown in the navbar (`v2026.07.15-0`).

- Runtime source of truth: `CAST_VERSION` in `.env` (read by
  `settings.CAST_VERSION`, surfaced to templates via
  `candidates.context_processors.cast_version`). Defaults to `dev` if unset.
- **Bump on each deploy:** edit `.env` (`CAST_VERSION=2026.07.16-0`), then
  `sudo docker compose up -d`. Setting it on the command line has no effect: the containers
  read `.env`.
- Increment the `-N` suffix for multiple builds on the same day.

*(Optional CI automation: bake it at image build with a Dockerfile
`ARG CAST_VERSION` → `ENV CAST_VERSION`, passed via compose `build.args`. Not wired
by default — the runtime env var is simpler.)*

---

## 8. Post-import verification checklist

- [ ] `http://<host>:8000/health/` says `"ok": true` (ingest may need a few minutes to catch up).
- [ ] `migrate` completed without error (check `logs migrate`).
- [ ] Login works; existing accounts present.
- [ ] Candidate real/bogus + classification state persisted.
- [ ] Navbar shows the expected `vYYYY.MM.DD-N`.
- [ ] Candidates list paints fast; photometry plots stream in per row.
- [ ] Cutouts render (after Step 6). Spot-check a few candidates.
- [ ] New alerts keep arriving.

---

## Rollback (to Postgres or a clean DB)

1. Stop CAST and put your backup in place as in step 4 (the playbook's is
   `~/cast-import/<time>/backup.sqlite3`).
2. To revert to Postgres: uncomment the `db` service + `depends_on` + `postgres_data`
   volume in `compose.yaml`, and swap the `.env` DB_* lines back.
3. `sudo docker compose up -d --build`.
