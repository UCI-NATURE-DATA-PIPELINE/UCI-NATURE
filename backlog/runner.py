"""Backlog runner: processes SD-card folders one at a time with the existing pipeline.

    python backlog/runner.py init   --folders backlog/folders.csv
    python backlog/runner.py run    [--limit N] [--max-attempts 3]
    python backlog/runner.py status
    python backlog/runner.py retry-failed

Run it with the same Python environment the pipeline uses, with CUDA PyTorch installed (see backlog/README.md).
It never edits pipeline code: it calls scripts/pipeline/run_pipeline.py.
It never deletes photos.
"""
import argparse
import csv
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    from backlog import state as st
except ImportError:  # running as `python backlog/runner.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import state as st

HERE = Path(__file__).resolve().parent
DEFAULT_REPO = HERE.parent

BURST_SECONDS = 300          # photos this close together are one burst
MAX_PHOTOS = 1_000_000       # the pipeline stops at 500 photos per run unless this is raised
STATUS_SUFFIX = "_NEEDS_REVIEW"  # students rename it to _DONE after review

# Files copied out of data/outputs after each folder (the pipeline overwrites them).
COPY_FILES = [
    "manifest.csv", "metadata.csv", "ml_outputs.csv",
    "speciesnet_results.csv", "speciesnet_review.csv",
]


def safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_") or "folder"


def count_rows(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        return max(0, sum(1 for _ in csv.reader(f)) - 1)


IMAGE_KEY_FIELDS = ("CameraName", "DeploymentFolder", "Image#", "Date", "Time")


def image_ids(path: Path) -> set:
    """One key per photo. Image# alone is not unique: camera counters restart (IMG_0001 again
    after 9999, or in a new 100RECNX/101RECNX subfolder), so date and time are part of the key."""
    if not path.exists():
        return set()
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        return {
            tuple((r.get(k) or "").strip() for k in IMAGE_KEY_FIELDS)
            for r in csv.DictReader(f)
            if (r.get("Image#") or "").strip()
        }


def humans_dropped(metadata: Path) -> int:
    """Photos with a human and no animal (dropped from outputs when --exclude-humans is used)."""
    if not metadata.exists():
        return 0
    with metadata.open(newline="", encoding="utf-8", errors="replace") as f:
        return sum(
            1 for r in csv.DictReader(f)
            if (r.get("has_human") or "").strip() == "1"
            and (r.get("has_animal") or "").strip() != "1"
        )


def cache_path(row: dict, args) -> Path:
    return Path(args.work_dir) / "cache" / f"{safe_name(row['name'])}.txt"


def staging_dir(repo: Path) -> Path:
    path = Path(os.getenv("UCI_NATURE_OUT_DIR", "data/staging"))
    return path if path.is_absolute() else repo / path


def build_command(row: dict, args, repo: Path) -> list[str]:
    cmd = [sys.executable, str(repo / args.pipeline)]
    if row["source"] == "local":
        cmd += ["--mode", "manual", "--folder", row["folder_id"]]
    else:
        # A per-folder cache (emptied before each attempt) stops the pipeline from skipping
        # photos that an earlier run, or the UI, already marked as processed.
        cmd += ["--mode", "auto", "--start_folders", row["folder_id"],
                "--per_folder", "--resume",
                "--max_files", str(MAX_PHOTOS), "--max_downloads", str(MAX_PHOTOS),
                "--cache", str(cache_path(row, args))]
    cmd += ["--burst_seconds", str(BURST_SECONDS), "--ml_burst_window", str(BURST_SECONDS)]
    if args.exclude_humans:
        cmd += ["--exclude_humans"]
    return cmd


def camera_name(folder_name: str) -> str:
    """'2020_04_30_Marshtrail' or '2022_11_09_Marshtrail_missing_pics' -> 'Marshtrail'.
    The pipeline expects to start at a site folder; started at a deployment folder it puts
    the photo file name in camera_location, so the runner sets it from the folder name."""
    rest = re.sub(r"^\d{4}_\d{2}_\d{2}_", "", folder_name)
    return rest.split("_")[0] or folder_name


def write_named_copy(src: Path, dest: Path, camera: str) -> None:
    with src.open(newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        fields, rows = reader.fieldnames or [], list(reader)
    if "camera_location" in fields:
        for r in rows:
            r["camera_location"] = camera
    with dest.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def expected_count(row: dict):
    value = str(row.get("expected", "")).strip()
    return int(value) if value.isdigit() else None


def clear_previous_outputs(repo: Path) -> None:
    """Remove the last folder's results so they can never be copied as this folder's results
    (the pipeline leaves them in place when it finds nothing new to process)."""
    data_out = repo / "data" / "outputs"
    by_location = data_out / "by_location"
    if by_location.exists():
        shutil.rmtree(by_location)
    for name in COPY_FILES + ["manifest_new.csv"]:
        (data_out / name).unlink(missing_ok=True)


def set_aside_staging(repo: Path, log) -> None:
    """Photos left in staging by a failed folder would be processed as part of the next folder.
    Move them aside (never delete) so each Drive folder starts from an empty staging folder."""
    staging = staging_dir(repo)
    if staging.exists() and any(p.is_file() for p in staging.rglob("*")):
        dest = staging.with_name(f"{staging.name}_leftover_{time.strftime('%Y%m%d_%H%M%S')}")
        staging.rename(dest)
        log.warning("staging was not empty, moved it to %s (delete it once you have checked it)", dest)


def collect_outputs(row: dict, repo: Path, out_root: Path, args, log) -> None:
    """Copy this folder's results out of data/outputs and fill in the counts."""
    data_out = repo / "data" / "outputs"
    dest = out_root / safe_name(row["name"])
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    by_location = data_out / "by_location"
    if by_location.exists():
        shutil.copytree(by_location, dest / "by_location")
    for name in COPY_FILES:
        if (data_out / name).exists():
            shutil.copy2(data_out / name, dest / name)

    indexed = count_rows(data_out / "manifest.csv")
    if indexed == 0:
        raise RuntimeError("the pipeline processed no photos (empty folder, or downloads failed)")
    seen = set()
    for csv_file in (dest / "by_location").glob("*.csv") if by_location.exists() else []:
        if csv_file.name.endswith("_results.csv") or csv_file.name in (
            "final_results.csv", "excluded_non_animal.csv", "animal_unclassified.csv",
        ):
            seen |= image_ids(csv_file)
    dropped = humans_dropped(data_out / "metadata.csv") if args.exclude_humans else 0
    accounted = len(seen) + dropped
    expected = expected_count(row)

    row["photo_count"] = str(indexed)
    row["accounted"] = str(accounted)
    if expected is not None and indexed != expected:
        row["check"] = f"MISSING {indexed}/{expected} downloaded"
    elif accounted != indexed:
        row["check"] = f"MISMATCH {accounted}/{indexed}"
    else:
        row["check"] = "ok"

    # a copy of the main results file, named for the folder so it is not merged with others,
    # with camera_location set to the site
    final = dest / "by_location" / "final_results.csv"
    if final.exists():
        write_named_copy(final, dest / f"{safe_name(row['name'])}{STATUS_SUFFIX}.csv", camera_name(row["name"]))


def process(row: dict, args, repo: Path, state_path: Path, rows: list[dict], log) -> None:
    row["status"] = "running"
    row["attempts"] = str(int(row["attempts"] or 0) + 1)
    row["started_at"], row["finished_at"], row["error"] = st.now(), "", ""
    st.save_state(state_path, rows)

    log_file = Path(args.work_dir) / "logs" / f"{safe_name(row['name'])}.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_command(row, args, repo)
    log.info("START %s (attempt %s)", row["name"], row["attempts"])
    t0 = time.time()
    try:
        clear_previous_outputs(repo)
        if row["source"] != "local":
            set_aside_staging(repo, log)
            cache = cache_path(row, args)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.unlink(missing_ok=True)
        env = dict(os.environ, UCI_NATURE_MAX_DOWNLOADS=str(MAX_PHOTOS), PYTHONUNBUFFERED="1")
        with log_file.open("a", encoding="utf-8") as lf:
            lf.write(f"\n=== {st.now()} attempt {row['attempts']}\n{' '.join(cmd)}\n")
            lf.flush()
            result = subprocess.run(cmd, cwd=str(repo), env=env, stdout=lf, stderr=subprocess.STDOUT)
        if result.returncode != 0:
            raise RuntimeError(f"pipeline exited with code {result.returncode}")
        collect_outputs(row, repo, Path(args.work_dir) / "outputs", args, log)
        row["status"] = "done"
    except Exception as exc:  # noqa: BLE001  keep the loop alive, record the reason
        row["status"] = "failed"
        row["error"] = str(exc)[:300]
        log.error("FAILED %s: %s", row["name"], exc)
    row["seconds"] = f"{time.time() - t0:.0f}"
    row["finished_at"] = st.now()
    st.save_state(state_path, rows)
    if row["status"] == "done":
        log.info("DONE %s: %s photos in %ss, check=%s",
                 row["name"], row["photo_count"], row["seconds"], row["check"])
        if row["check"] != "ok":
            log.warning("COUNT CHECK FAILED for %s: %s", row["name"], row["check"])


def cmd_init(args, state_path: Path) -> None:
    with open(args.folders, newline="", encoding="utf-8") as f:
        folders = []
        for r in csv.DictReader(f):
            folder_id = (r.get("folder_id") or "").strip()
            if folder_id:
                folders.append({
                    "folder_id": folder_id,
                    "name": (r.get("name") or folder_id).strip(),
                    "source": (r.get("source") or "drive").strip(),
                    "expected": (r.get("expected") or "").strip(),
                })
    rows = st.load_state(state_path)
    added = st.add_folders(rows, folders)
    st.save_state(state_path, rows)
    print(f"Added {added} folder(s). Total: {len(rows)}.")


def gpu_ready(log, allow_cpu: bool) -> bool:
    try:
        import torch
    except ImportError:
        log.error("torch is not installed in this Python (wrong environment?), so SpeciesNet cannot use a GPU")
        return allow_cpu
    if torch.cuda.is_available():
        log.info("GPU ready: %s", torch.cuda.get_device_name(0))
        return True
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():  # Apple Silicon Mac: SpeciesNet uses "mps" by itself
        log.info("GPU ready: Apple Silicon (MPS)")
        return True
    log.error("No GPU visible to PyTorch (CPU-only build?)")
    return allow_cpu


def cmd_run(args, state_path: Path, repo: Path, log) -> None:
    if not gpu_ready(log, args.allow_cpu):
        sys.exit("No GPU found. Activate the environment with CUDA PyTorch (see backlog/README.md), or use --allow-cpu to run slowly.")
    rows = st.load_state(state_path)
    if not rows:
        sys.exit("State is empty. Run: python backlog/runner.py init --folders <file>")
    fixed = st.reset_interrupted(rows)
    if fixed:
        log.warning("%d interrupted folder(s) reset to pending", fixed)
    st.save_state(state_path, rows)
    todo = st.runnable(rows, args.max_attempts)
    if args.limit:
        todo = todo[: args.limit]
    log.info("%d folder(s) to run", len(todo))
    for row in todo:
        process(row, args, repo, state_path, rows, log)
    cmd_status(args, state_path)


def cmd_status(args, state_path: Path) -> None:
    rows = st.load_state(state_path)
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in sorted(st.STATUSES)}
    photos = sum(int(r["photo_count"] or 0) for r in rows if r["status"] == "done")
    mismatches = [f"{r['name']} ({r['check']})" for r in rows if r["check"] not in ("", "ok")]
    print(f"Folders: {len(rows)}  " + "  ".join(f"{k}={v}" for k, v in counts.items()))
    print(f"Photos processed: {photos}")
    if mismatches:
        print("Count checks that failed:", ", ".join(mismatches))
    for r in rows:
        if r["status"] == "failed":
            print(f"  FAILED {r['name']} (attempts {r['attempts']}): {r['error']}")


def cmd_retry_failed(args, state_path: Path) -> None:
    rows = st.load_state(state_path)
    n = 0
    for r in rows:
        if r["status"] == "failed":
            r["status"], r["attempts"] = "pending", "0"
            n += 1
    st.save_state(state_path, rows)
    print(f"{n} failed folder(s) set back to pending.")


def main() -> None:
    p = argparse.ArgumentParser(description="Backlog runner")
    p.add_argument("command", choices=["init", "run", "status", "retry-failed"])
    p.add_argument("--folders", help="CSV with folder_id,name,source (for init)")
    p.add_argument("--state", default=str(HERE / "state.csv"))
    p.add_argument("--work-dir", default=str(HERE), help="where logs/ and outputs/ go (default: backlog/)")
    p.add_argument("--repo-root", default=str(DEFAULT_REPO))
    p.add_argument("--pipeline", default="scripts/pipeline/run_pipeline.py")
    p.add_argument("--limit", type=int, default=0, help="run at most N folders")
    p.add_argument("--max-attempts", type=int, default=3)
    p.add_argument("--allow-cpu", action="store_true", help="run even if no GPU is found")
    p.add_argument("--exclude-humans", action="store_true",
                   help="drop human-only photos from outputs (off = they stay in excluded_non_animal.csv)")
    args = p.parse_args()

    log_dir = Path(args.work_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(log_dir / "runner.log", encoding="utf-8"),
                  logging.StreamHandler()],
    )
    log = logging.getLogger("backlog")
    state_path, repo = Path(args.state), Path(args.repo_root)

    if args.command == "init":
        if not args.folders:
            sys.exit("init needs --folders")
        cmd_init(args, state_path)
    elif args.command == "run":
        cmd_run(args, state_path, repo, log)
    elif args.command == "status":
        cmd_status(args, state_path)
    else:
        cmd_retry_failed(args, state_path)


if __name__ == "__main__":
    main()