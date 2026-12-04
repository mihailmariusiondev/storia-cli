"""Local observations of complete searches, scoped by the normalized query."""
import json
import sqlite3
from contextlib import closing

from .transport import utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY,
    scope TEXT NOT NULL,
    observed_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS snapshots_by_scope ON snapshots(scope, id);
CREATE TABLE IF NOT EXISTS observations (
    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
    listing_id TEXT NOT NULL,
    listing TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, listing_id)
);
CREATE INDEX IF NOT EXISTS observations_by_listing ON observations(listing_id, snapshot_id);
"""


def scope(query):
    return json.dumps(query, sort_keys=True, separators=(",", ":"))


def store(path, query, rows):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    observed = utc()
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA)
        stored_rows = [
            {key: row[key] for key in ("id", "url", "title", "price", "source_url", "retrieved_utc")}
            for row in rows
        ]
        with db:
            snapshot = db.execute(
                "INSERT INTO snapshots(scope, observed_utc) VALUES (?, ?)", (scope(query), observed)
            ).lastrowid
            db.executemany(
                "INSERT INTO observations VALUES (?, ?, ?)",
                [(snapshot, row["id"], json.dumps(row, ensure_ascii=False)) for row in stored_rows],
            )
    return {"snapshot_id": snapshot, "observed_utc": observed, "count": len(rows), "scope": query}


def diff(path, query):
    output = {"scope": query, "baseline": None, "latest": None, "items": []}
    if not path.exists():
        return output
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        # Keep both reads on one SQLite snapshot when another invocation records results.
        db.execute("BEGIN")
        snapshots = db.execute(
            "SELECT id, observed_utc FROM snapshots WHERE scope = ? ORDER BY id DESC LIMIT 2",
            (scope(query),),
        ).fetchall()
        if snapshots:
            output["latest"] = dict(zip(("id", "observed_utc"), snapshots[0]))
        if len(snapshots) < 2:
            return output
        output["baseline"] = dict(zip(("id", "observed_utc"), snapshots[1]))
        latest, prior = [
            {listing_id: json.loads(row) for listing_id, row in db.execute(
                "SELECT listing_id, listing FROM observations WHERE snapshot_id = ?", (snapshot_id,)
            )}
            for snapshot_id, _ in snapshots
        ]
    for listing_id in sorted(latest.keys() | prior.keys()):
        before, after = prior.get(listing_id), latest.get(listing_id)
        if before is None:
            change = "new"
        elif after is None:
            change = "removed"
        elif before["price"] != after["price"]:
            change = ("repriced" if all(row["price"]["value"] is not None for row in (before, after))
                      else "price_visibility_changed")
        else:
            continue
        output["items"].append({**(after or before), "change": change, "before": before, "after": after})
    return output


def history(path, listing_id):
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            """SELECT snapshots.id, scope, observed_utc, listing FROM observations
               JOIN snapshots ON snapshots.id = observations.snapshot_id
               WHERE listing_id = ? ORDER BY snapshots.id""",
            (listing_id,),
        )
        return [{**json.loads(row), "snapshot_id": snapshot, "scope": json.loads(query),
                 "observed_utc": observed} for snapshot, query, observed, row in rows]
