"""State file for the backlog runner: one CSV row per SD-card folder.

The file is rewritten after every change (temp file, then rename), so a crash
can never leave a half-written state file.
"""
import csv
import os
from datetime import datetime
from pathlib import Path

FIELDS = [
    "folder_id",      # Drive folder ID, or local folder path
    "name",           # readable name, also used for the output folder
    "source",         # "drive" or "local"
    "status",         # pending / running / done / failed
    "expected",       # photos the Drive index says are in the folder (optional)
    "photo_count",    # rows in manifest.csv (photos downloaded and indexed)
    "accounted",      # photos found in output files (+ humans dropped)
    "check",          # "ok" or "MISMATCH x/y"
    "attempts",
    "started_at",
    "finished_at",
    "seconds",
    "error",
    "review_status",  # not_started / in_progress / done (you set this by hand)
]
STATUSES = {"pending", "running", "done", "failed"}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load_state(path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        for field in FIELDS:
            row.setdefault(field, "")
    return rows


def save_state(path, rows: list[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)  # atomic on Windows, macOS and Linux


def new_row(folder_id: str, name: str, source: str, expected: str = "") -> dict:
    row = {field: "" for field in FIELDS}
    row.update(
        folder_id=folder_id, name=name, source=source, expected=str(expected or ""),
        status="pending", attempts="0", review_status="not_started",
    )
    return row


def add_folders(rows: list[dict], folders: list[dict]) -> int:
    """Add folders that are not already in the state. Returns how many were added."""
    known = {r["folder_id"] for r in rows}
    added = 0
    for f in folders:
        if f["folder_id"] not in known:
            rows.append(new_row(f["folder_id"], f["name"], f["source"], f.get("expected", "")))
            known.add(f["folder_id"])
            added += 1
    return added


def reset_interrupted(rows: list[dict]) -> int:
    """A folder still marked 'running' was interrupted (crash, power loss, Ctrl+C)."""
    count = 0
    for row in rows:
        if row["status"] == "running":
            row["status"] = "pending"
            row["error"] = "interrupted, will retry"
            count += 1
    return count


def runnable(rows: list[dict], max_attempts: int) -> list[dict]:
    """Pending folders, then failed folders that still have attempts left."""
    pending = [r for r in rows if r["status"] == "pending"]
    retry = [
        r for r in rows
        if r["status"] == "failed" and int(r["attempts"] or 0) < max_attempts
    ]
    return pending + retry