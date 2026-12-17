#!/usr/bin/env python3
"""SQLite helpers for import-legacy.yml. Standard library only: also runs on the legacy host.

    cast_db.py applied DB               candidates migrations applied to DB, as a JSON list
    cast_db.py snapshot SRC DST         consistent copy of SRC, even while it is being written to
    cast_db.py counts DB                row counts of the tables an import must preserve, as JSON
    cast_db.py local-only OLD NEW CSV   what people entered in OLD that NEW lacks or has differently
"""
import csv
import json
import os
import sqlite3
import sys

COUNTED = (
    "auth_user", "django_comments", "candidates_candidate", "candidates_candidatealert",
    "candidates_candidatephotometry", "candidates_candidatedataproduct",
)
# What people set by hand, or what records that a report was sent
MARKS = (
    "real_bogus", "classification", "marked_for_followup", "ToO_name", "tns_name",
    "reported_by_LAST", "reported_to_astro_colibri",
)


def connect(path):
    """Open an existing database; never create one from a mistyped path."""
    return sqlite3.connect(f"file:{os.path.abspath(path)}?mode=rw", uri=True, timeout=60)


def applied(path):
    rows = connect(path).execute(
        "SELECT name FROM django_migrations WHERE app = 'candidates' ORDER BY name"
    )
    print(json.dumps([name for (name,) in rows]))


def snapshot(source, target):
    if os.path.exists(target):
        sys.exit(f"{target} already exists")
    src, dst = connect(source), sqlite3.connect(target)
    src.backup(dst)
    result = dst.execute("PRAGMA integrity_check").fetchone()[0]
    dst.close()
    if result != "ok":
        sys.exit(f"integrity check of {target} failed: {result}")


def counts(path):
    db = connect(path)
    print(json.dumps(
        {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in COUNTED}
    ))


def local_only(old_path, new_path, csv_path):
    old, new = connect(old_path), connect(new_path)
    # The ids of the two databases have diverged, so candidates are matched by their alerts' files,
    # and by name (some have no alerts). Names can repeat, so one may match several.
    columns = ", ".join(("id", "name", "real_bogus_user") + MARKS)
    new_rows, new_by_name = {}, {}
    for row in new.execute(f"SELECT {columns} FROM candidates_candidate"):
        new_rows[row[0]] = row
        new_by_name.setdefault(row[1], set()).add(row[0])
    files = "SELECT filename, candidate_id FROM candidates_candidatealert WHERE filename IS NOT NULL"
    new_by_file = dict(new.execute(files))
    matches = {}
    for filename, candidate in old.execute(files):
        if filename in new_by_file:
            matches.setdefault(candidate, set()).add(new_by_file[filename])

    names, rows = {}, []
    for row in old.execute(f"SELECT {columns} FROM candidates_candidate ORDER BY id"):
        names[str(row[0])] = row[1]
        ids = matches.get(row[0], set()) | new_by_name.get(row[1], set())
        others = [new_rows[i] for i in sorted(ids)]
        for i, field in enumerate(MARKS, start=3):
            value = row[i]
            # 0 is an answer for real_bogus ("bogus"), but only a default for the others
            entered = value is not None if field == "real_bogus" else bool(value)
            if entered and all(other[i] != value for other in others):
                user = row[2] if field == "real_bogus" else ""
                other = others[0] if others else None
                rows.append((row[1], other[1] if other else "", field, value,
                             other[i] if other else None, user))

    query = "SELECT user_name, comment, object_pk FROM django_comments WHERE NOT is_removed"
    present = {(user, text) for user, text, _ in new.execute(query)}
    for user, text, pk in old.execute(query):
        if (user, text) not in present:
            rows.append((names.get(pk, pk), "", "comment", text, "", user))

    users = "SELECT username FROM auth_user"
    for (user,) in sorted(set(old.execute(users)) - set(new.execute(users))):
        rows.append(("", "", "account", user, "", user))

    with open(csv_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(("candidate", "imported_candidate", "field", "here", "imported", "user"))
        writer.writerows(rows)
    print(len(rows))


COMMANDS = {
    "applied": (applied, 1), "snapshot": (snapshot, 2),
    "counts": (counts, 1), "local-only": (local_only, 3),
}

if __name__ == "__main__":
    command, nargs = COMMANDS.get(sys.argv[1] if len(sys.argv) > 1 else "", (None, 0))
    if command is None or len(sys.argv) != nargs + 2:
        sys.exit(__doc__)
    command(*sys.argv[2:])
