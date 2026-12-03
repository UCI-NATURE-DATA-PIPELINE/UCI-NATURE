"""Count unprocessed photos per location. READ-ONLY on Google Drive.

A deployment folder (one SD-card visit, e.g. 2024_11_26_BonitaCanyon1) counts as:
  processed    a review sheet with DONE/COMPLETED in its name has a date within
               --tolerance days of the folder date (or the folder name ends in _DONE)
  in_progress  a review sheet exists nearby but is not marked DONE/COMPLETED
  unprocessed  no review sheet nearby
  undated      the folder name does not start with a date (e.g. UNKNOWN_DATE..., Original (OLD) position)
  excluded     the folder name says "NO NEED TO BE PROCESSED"

Sheet names can be new style (2024_11_26_Site_DONE) or old style (1_Marshtrail_100819_101819_DONE,
where the first date is the deployment start). Google Sheets and .xlsx files are both read.
ZIP files are listed as a warning, because photos inside a zip are not indexed.

Photo counts come from the Drive index (build_index.py output); the sheets are listed
from Drive here, because the index skips non-image files.

    python backlog/index_sheets.py --index data/outputs/backlog_index.csv

Writes backlog/outputs/unprocessed_by_location.csv and backlog/outputs/folder_status.csv.

To make the runner's folder list from the unprocessed folders (nothing else is changed):

    python backlog/index_sheets.py --index data/outputs/backlog_index.csv --sheets-csv backlog/outputs/sheets.csv \\
        --runner-folders backlog/folders.csv --site Marshtrail
"""
import argparse
import csv
import re
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]  # read-only on purpose
SHEET_MIME = "application/vnd.google-apps.spreadsheet"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"  # some old sheets are .xlsx
SHEET_MIMES = (SHEET_MIME, XLSX_MIME)
ZIP_MIMES = ("application/zip", "application/x-zip-compressed")  # photos inside zips are NOT indexed
FOLDER_MIME = "application/vnd.google-apps.folder"
DATE_RE = re.compile(r"^(\d{4})[_-]?(\d{2})[_-]?(\d{2})")
# old Marshtrail sheets: 1_Marshtrail_100819_101819_DONE  (number, MMDDYY start, MMDDYY end)
OLD_SHEET_RE = re.compile(r"(?<!\d)(\d{2})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?!\d)")
DONE_RE = re.compile(r"(?<![a-z])(done|completed?)(?![a-z])", re.IGNORECASE)
EXCLUDE_RE = re.compile(r"no need to be processed", re.IGNORECASE)  # folders the lab marked as not needed


# ---------- pure helpers (no Drive needed, easy to test) ----------

def parse_date(name: str):
    """'2024_11_26_BonitaCanyon1' or '20200917_BonitaCanyon1_COMPLETED' -> date, else None."""
    m = DATE_RE.match(name.strip())
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_sheet_date(name: str):
    """Sheet date = the date the deployment started. Handles both naming styles:
    '2024_11_26_BonitaCanyon1_DONE' and '1_Marshtrail_100819_101819_DONE' (start 2019-10-08)."""
    d = parse_date(name)
    if d:
        return d
    m = OLD_SHEET_RE.search(name)
    if not m:
        return None
    try:
        return date(2000 + int(m.group(3)), int(m.group(1)), int(m.group(2)))
    except ValueError:
        return None


def is_done(name: str) -> bool:
    return bool(DONE_RE.search(name))


def match_folders_to_sheets(folders, sheets, tolerance):
    """folders: [(name, date)], sheets: [(name, date)].
    One sheet matches at most one folder (closest dates first). Returns {folder_index: sheet_index}."""
    pairs = sorted(
        (abs((fd - sd).days), fi, si)
        for fi, (_, fd) in enumerate(folders)
        for si, (_, sd) in enumerate(sheets)
        if abs((fd - sd).days) <= tolerance
    )
    used_f, used_s, out = set(), set(), {}
    for _, fi, si in pairs:
        if fi in used_f or si in used_s:
            continue
        used_f.add(fi)
        used_s.add(si)
        out[fi] = si
    return out


def classify(folder_rows, sheets_by_site, tolerance):
    """folder_rows: list of dicts with site, folder, photos, folder_done.
    Adds date, status, sheet. Returns (rows, unmatched_sheet_count)."""
    by_site = defaultdict(list)
    for r in folder_rows:
        r["date"] = parse_date(r["folder"])
        by_site[r["site"]].append(r)

    unmatched = 0
    for site, rows in by_site.items():
        sheets = [(n, parse_sheet_date(n)) for n in sheets_by_site.get(site, [])]
        sheets = [(n, d) for n, d in sheets if d is not None]
        dated = [r for r in rows if r["date"] is not None]
        match = match_folders_to_sheets([(r["folder"], r["date"]) for r in dated], sheets, tolerance)
        unmatched += len(sheets) - len(match)
        for i, r in enumerate(dated):
            if i in match:
                sheet_name = sheets[match[i]][0]
                r["sheet"] = sheet_name
                r["status"] = "processed" if (is_done(sheet_name) or r["folder_done"]) else "in_progress"
            else:
                r["sheet"] = ""
                r["status"] = "processed" if r["folder_done"] else "unprocessed"
        for r in rows:
            if r["date"] is None:
                r["sheet"] = ""
                if EXCLUDE_RE.search(r["folder"]):
                    r["status"] = "excluded"
                else:
                    r["status"] = "processed" if r["folder_done"] else "undated"
    return folder_rows, unmatched


def summarize(folder_rows):
    sites = defaultdict(lambda: {"folders": 0, "photos": 0, "processed": 0, "in_progress": 0,
                                 "unprocessed": 0, "undated": 0, "excluded": 0})
    for r in folder_rows:
        s = sites[r["site"]]
        s["folders"] += 1
        s["photos"] += r["photos"]
        s[r["status"]] += r["photos"]
    return sites


def runner_rows(folder_rows, sites, include_in_progress=False):
    """Rows for the runner's folders.csv: the unprocessed deployment folders of the chosen sites."""
    wanted = {"unprocessed"} | ({"in_progress"} if include_in_progress else set())
    rows = [r for r in folder_rows
            if r["status"] in wanted and r.get("folder_id") and (not sites or r["site"] in sites)]
    rows.sort(key=lambda r: (r["site"], r["date"] or date.min))
    # Name = the deployment folder name (date first, e.g. 2024_11_26_Marshtrail) so output files sort by date.
    # Only if two sites share a folder name is the site added in front.
    counts = Counter(r["folder"] for r in rows)
    return [{"folder_id": r["folder_id"],
             "name": r["folder"] if counts[r["folder"]] == 1 else f"{r['site']}_{r['folder']}",
             "source": "drive", "expected": r["photos"]} for r in rows]


def load_folders(index_path: Path):
    """Group the Drive index by (site, deployment folder). Returns (folder rows, total photos)."""
    counts = defaultdict(lambda: {"photos": 0, "folder_done": False})
    total = 0
    with index_path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            key = (row["site"], row["deployment_folder"])
            counts[key]["photos"] += 1
            if row.get("status") == "DONE":
                counts[key]["folder_done"] = True
            total += 1
    rows = [{"site": s, "folder": d, "photos": v["photos"], "folder_done": v["folder_done"]}
            for (s, d), v in sorted(counts.items())]
    return rows, total


# ---------- Drive (read-only) ----------

def _list_children(drive, parent_id, mimes, drive_id, retries=3):
    mime_q = " or ".join(f"mimeType = '{m}'" for m in mimes)
    items, token = [], None
    while True:
        for attempt in range(retries):
            try:
                resp = drive.files().list(
                    q=f"'{parent_id}' in parents and trashed = false and ({mime_q})",
                    fields="nextPageToken, files(id, name)",
                    pageSize=1000,
                    pageToken=token,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                    corpora="drive",
                    driveId=drive_id,
                ).execute()
                break
            except Exception as e:  # transient API errors: wait and retry
                if attempt == retries - 1:
                    raise
                print(f"  retrying after error: {e!r}")
                time.sleep(2 ** attempt)
        items.extend(resp.get("files", []))
        token = resp.get("nextPageToken")
        if not token:
            return items


def list_sheets_by_site(root_id, key_file):
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_file(key_file, scopes=SCOPES)
    drive = build("drive", "v3", credentials=creds)
    sheets_by_site, zips_by_site, folder_ids = {}, {}, {}
    sites = _list_children(drive, root_id, (FOLDER_MIME,), root_id)
    for i, site in enumerate(sites, 1):
        names = [s["name"] for s in _list_children(drive, site["id"], SHEET_MIMES, root_id)]
        zips = [z["name"] for z in _list_children(drive, site["id"], ZIP_MIMES, root_id)]
        subfolders = _list_children(drive, site["id"], (FOLDER_MIME,), root_id)
        sheets_by_site[site["name"]] = names
        folder_ids[site["name"]] = {f["name"]: f["id"] for f in subfolders}
        if zips:
            zips_by_site[site["name"]] = zips
        print(f"[{i}/{len(sites)}] {site['name']}: {len(names)} sheets, {len(zips)} zips, {len(subfolders)} folders")
    return sheets_by_site, zips_by_site, folder_ids


# ---------- CSV files ----------

def read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def flatten(by_site, field):
    """{site: [names]} -> rows for write_csv."""
    return [{"site": site, field: n} for site, names in sorted(by_site.items()) for n in names]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--index", default="data/outputs/drive_index.csv")
    ap.add_argument("--root", default="0ACQBvZlfUN2CUk9PVA", help="Drive root (shared drive) ID")
    ap.add_argument("--key", default="secrets/inf191a-uci-nature-sa.json", help="service account key file")
    ap.add_argument("--tolerance", type=int, default=2, help="days between folder date and sheet date")
    ap.add_argument("--out-dir", default="backlog/outputs")
    ap.add_argument("--sheets-csv", default="", help="reuse a saved sheet listing instead of calling Drive")
    ap.add_argument("--runner-folders", default="", help="write the runner's folders.csv (unprocessed folders) to this path")
    ap.add_argument("--site", default="", help="with --runner-folders: comma-separated locations, e.g. Marshtrail")
    ap.add_argument("--include-in-progress", action="store_true", help="with --runner-folders: also in-progress folders")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    folders, total_photos = load_folders(Path(args.index))
    zips_by_site = {}
    if args.sheets_csv:  # reuse a saved listing, no Drive calls
        sheets_path = Path(args.sheets_csv)
        id_rows = read_rows(sheets_path.with_name("folder_ids.csv"))
        sheets_by_site = defaultdict(list)
        for r in read_rows(sheets_path):
            sheets_by_site[r["site"]].append(r["sheet_name"])
    else:
        sheets_by_site, zips_by_site, ids_by_site = list_sheets_by_site(args.root, args.key)
        id_rows = [{"site": s, "folder": name, "folder_id": fid}
                   for s, folders in sorted(ids_by_site.items()) for name, fid in sorted(folders.items())]
        write_csv(out_dir / "sheets.csv", ["site", "sheet_name"], flatten(sheets_by_site, "sheet_name"))
        write_csv(out_dir / "zips.csv", ["site", "zip_name"], flatten(zips_by_site, "zip_name"))
        write_csv(out_dir / "folder_ids.csv", ["site", "folder", "folder_id"], id_rows)
    folder_ids = {(r["site"], r["folder"]): r["folder_id"] for r in id_rows}

    folders, unmatched = classify(folders, sheets_by_site, args.tolerance)
    for r in folders:
        r["folder_id"] = folder_ids.get((r["site"], r["folder"]), "")
    sites = summarize(folders)

    order = sorted(sites, key=str.lower)
    cols = ["folders", "photos", "processed", "in_progress", "unprocessed", "undated", "excluded"]
    print(f"\n{'location':<28}" + "".join(f"{c:>13}" for c in cols))
    totals = dict.fromkeys(cols, 0)
    rows_out = []
    for s in order:
        v = sites[s]
        print(f"{s:<28}" + "".join(f"{v[c]:>13,}" for c in cols))
        rows_out.append({"location": s, **v})
        for c in cols:
            totals[c] += v[c]
    print(f"{'TOTAL':<28}" + "".join(f"{totals[c]:>13,}" for c in cols))

    check = "OK" if totals["photos"] == total_photos else "MISMATCH"
    print(f"\nphotos in index: {total_photos:,} | photos counted: {totals['photos']:,} -> {check}")
    print(f"sheets with no matching folder: {unmatched}")
    if zips_by_site:
        print("\nZIP files (photos inside are NOT counted above, ask what they are):")
        for site, names in sorted(zips_by_site.items()):
            for n in names:
                print(f"  {site}: {n}")

    write_csv(out_dir / "unprocessed_by_location.csv", ["location"] + cols, rows_out)
    write_csv(out_dir / "folder_status.csv", ["site", "folder", "folder_id", "date", "photos", "status", "sheet"], folders)
    print(f"wrote {out_dir / 'unprocessed_by_location.csv'} and {out_dir / 'folder_status.csv'}")

    if args.runner_folders:
        wanted = {s.strip() for s in args.site.split(",") if s.strip()}
        todo = runner_rows(folders, wanted, args.include_in_progress)
        write_csv(Path(args.runner_folders), ["folder_id", "name", "source", "expected"], todo)
        print(f"wrote {len(todo)} folder(s) for the runner -> {args.runner_folders}")


if __name__ == "__main__":
    main()