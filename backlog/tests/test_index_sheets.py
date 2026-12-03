import csv
import subprocess
import sys
from datetime import date
from pathlib import Path

BACKLOG = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKLOG))

import index_sheets as ix  # noqa: E402


def test_parse_date_both_formats():
    assert ix.parse_date("2024_11_26_BonitaCanyon1_DONE") == date(2024, 11, 26)
    assert ix.parse_date("20200917_BonitaCanyon1_COMPLETED") == date(2020, 9, 17)
    assert ix.parse_date("UNKNOWN_DATE2020") is None
    assert ix.parse_date("Original (OLD) position") is None
    assert ix.parse_date("2024_13_40_Bad") is None


def test_is_done():
    assert ix.is_done("2024_11_26_BonitaCanyon1_DONE")
    assert ix.is_done("20200917_BonitaCanyon1_COMPLETED")
    assert ix.is_done("2023_01_01_x_done")
    assert not ix.is_done("2023_01_01_abandoned")
    assert not ix.is_done("2023_01_01_BonitaCanyon1")


def test_old_style_sheet_names():
    assert ix.parse_sheet_date("1_Marshtrail_100819_101819_DONE") == date(2019, 10, 8)
    assert ix.parse_sheet_date("9_Marshtrail_033120_043020_DONE .xlsx") == date(2020, 3, 31)
    assert ix.parse_sheet_date("2024_04_11_Marshtrail_DONE") == date(2024, 4, 11)
    assert ix.parse_sheet_date("notes") is None
    assert ix.is_done("9_Marshtrail_033120_043020_DONE .xlsx")


def test_marshtrail_old_folders_and_excluded():
    rows = [
        {"site": "M", "folder": "2019_10_08_Marshtrail_StartDate", "photos": 4, "folder_done": False},
        {"site": "M", "folder": "2020_03_31_Marshtrail", "photos": 6, "folder_done": False},
        {"site": "M", "folder": "2020_04_30_Marshtrail", "photos": 8, "folder_done": False},
        {"site": "M", "folder": "*** Marsh Trail (NOT HISTORICAL)_NO NEED TO BE PROCESSED", "photos": 9,
         "folder_done": False},
    ]
    sheets = {"M": ["1_Marshtrail_100819_101819_DONE", "9_Marshtrail_033120_043020_DONE .xlsx"]}
    out, _ = ix.classify(rows, sheets, 2)
    status = {r["folder"][:12]: r["status"] for r in out}
    assert status["2019_10_08_M"] == "processed"
    assert status["2020_03_31_M"] == "processed"
    assert status["2020_04_30_M"] == "unprocessed"
    assert status["*** Marsh Tr"] == "excluded"


def test_one_sheet_matches_one_folder():
    folders = [("a", date(2022, 7, 15)), ("b", date(2022, 7, 16))]
    sheets = [("s", date(2022, 7, 16))]
    assert ix.match_folders_to_sheets(folders, sheets, 2) == {1: 0}  # closest wins


def test_classify_and_summarize():
    rows = [
        {"site": "S", "folder": "2024_11_26_S", "photos": 10, "folder_done": False},   # done sheet
        {"site": "S", "folder": "2023_10_30_S", "photos": 20, "folder_done": False},   # sheet 1 day off, not done
        {"site": "S", "folder": "2022_01_21_S", "photos": 30, "folder_done": False},   # no sheet
        {"site": "S", "folder": "UNKNOWN_DATE", "photos": 5, "folder_done": False},    # undated
        {"site": "S", "folder": "2021_01_01_S_DONE", "photos": 7, "folder_done": True},  # folder marked
    ]
    sheets = {"S": ["2024_11_26_S_DONE", "2023_10_31_S", "2019_01_01_S_DONE"]}
    out, unmatched = ix.classify(rows, sheets, 2)
    status = {r["folder"]: r["status"] for r in out}
    assert status == {
        "2024_11_26_S": "processed",
        "2023_10_30_S": "in_progress",
        "2022_01_21_S": "unprocessed",
        "UNKNOWN_DATE": "undated",
        "2021_01_01_S_DONE": "processed",
    }
    assert unmatched == 1  # the 2019 sheet has no folder
    s = ix.summarize(out)["S"]
    assert (s["photos"], s["processed"], s["in_progress"], s["unprocessed"], s["undated"]) == (72, 17, 20, 30, 5)


def test_cli_with_saved_sheets(tmp_path):
    index = tmp_path / "idx.csv"
    fields = ["file_name", "file_id", "drive_folder_id", "mimeType", "modifiedTime", "size",
              "drive_path", "site", "deployment_folder", "deployment_id", "status"]
    with index.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for i in range(3):
            w.writerow({"file_name": f"a{i}.jpg", "file_id": f"x{i}", "site": "Marsh",
                        "deployment_folder": "2024_11_26_Marsh", "status": ""})
        w.writerow({"file_name": "b.jpg", "file_id": "y", "site": "Marsh",
                    "deployment_folder": "2022_01_21_Marsh", "status": ""})
    sheets = tmp_path / "sheets.csv"
    sheets.write_text("site,sheet_name\nMarsh,2024_11_26_Marsh_DONE\n")
    res = subprocess.run(
        [sys.executable, str(BACKLOG / "index_sheets.py"), "--index", str(index),
         "--sheets-csv", str(sheets), "--out-dir", str(tmp_path / "out")],
        capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert "-> OK" in res.stdout
    rows = list(csv.DictReader((tmp_path / "out" / "unprocessed_by_location.csv").open()))
    assert rows[0]["processed"] == "3" and rows[0]["unprocessed"] == "1"


def test_runner_rows():
    rows = [
        {"site": "M", "folder": "2024_02_01_M", "folder_id": "B", "date": date(2024, 2, 1), "photos": 7, "status": "unprocessed"},
        {"site": "M", "folder": "2024_01_01_M", "folder_id": "A", "date": date(2024, 1, 1), "photos": 5, "status": "unprocessed"},
        {"site": "M", "folder": "2023_01_01_M", "folder_id": "C", "date": date(2023, 1, 1), "photos": 9, "status": "processed"},
        {"site": "M", "folder": "2023_06_01_M", "folder_id": "D", "date": date(2023, 6, 1), "photos": 2, "status": "in_progress"},
        {"site": "X", "folder": "2024_01_01_X", "folder_id": "E", "date": date(2024, 1, 1), "photos": 3, "status": "unprocessed"},
        {"site": "M", "folder": "2024_03_01_M", "folder_id": "", "date": date(2024, 3, 1), "photos": 4, "status": "unprocessed"},
    ]
    out = ix.runner_rows(rows, {"M"})
    assert [r["folder_id"] for r in out] == ["A", "B"]                       # oldest first, only unprocessed with an ID
    assert out[0] == {"folder_id": "A", "name": "2024_01_01_M", "source": "drive", "expected": 5}
    assert [r["folder_id"] for r in ix.runner_rows(rows, {"M"}, include_in_progress=True)] == ["D", "A", "B"]
    assert {r["folder_id"] for r in ix.runner_rows(rows, set())} == {"A", "B", "E"}


def test_runner_names_add_site_only_when_duplicated():
    rows = [
        {"site": "A", "folder": "2024_01_01_x", "folder_id": "1", "date": date(2024, 1, 1), "photos": 1, "status": "unprocessed"},
        {"site": "B", "folder": "2024_01_01_x", "folder_id": "2", "date": date(2024, 1, 1), "photos": 1, "status": "unprocessed"},
        {"site": "B", "folder": "2024_02_01_y", "folder_id": "3", "date": date(2024, 2, 1), "photos": 1, "status": "unprocessed"},
    ]
    names = [r["name"] for r in ix.runner_rows(rows, set())]
    assert names == ["A_2024_01_01_x", "B_2024_01_01_x", "2024_02_01_y"]