"""End-to-end test of the runner with a fake pipeline (no model, no Drive)."""
import csv
import subprocess
import sys
import textwrap
from pathlib import Path

BACKLOG = Path(__file__).resolve().parents[1]

FAKE = textwrap.dedent('''
    import csv, sys
    from pathlib import Path
    folder = sys.argv[sys.argv.index("--folder") + 1]
    if "bad" in folder:
        sys.exit(3)
    out = Path("data/outputs"); (out / "by_location").mkdir(parents=True, exist_ok=True)
    def w(p, rows, fields):
        with open(p, "w", newline="") as f:
            d = csv.DictWriter(f, fieldnames=fields); d.writeheader(); d.writerows(rows)
    w(out / "manifest.csv", [{"x": i} for i in range(5)], ["x"])
    w(out / "metadata.csv", [{"has_human": "1" if i == 4 else "0", "has_animal": "0"} for i in range(5)],
      ["has_human", "has_animal"])
    w(out / "by_location" / "final_results.csv", [{"Image#": str(i)} for i in range(3)], ["Image#"])
    w(out / "by_location" / "excluded_non_animal.csv", [{"Image#": "3"}], ["Image#"])
''')


def run(repo, *args):
    return subprocess.run(
        [sys.executable, str(BACKLOG / "runner.py"), *args, "--repo-root", str(repo),
         "--state", str(repo / "state.csv"), "--pipeline", "fake_pipeline.py", "--allow-cpu",
         "--work-dir", str(repo / "work")],
        capture_output=True, text=True,
    )


def test_run_retry_and_reconcile(tmp_path):
    (tmp_path / "fake_pipeline.py").write_text(FAKE)
    folders = tmp_path / "folders.csv"
    folders.write_text("folder_id,name,source\ngood_dir,Good,local\nbad_dir,Bad,local\n")
    assert run(tmp_path, "init", "--folders", str(folders)).returncode == 0
    # without --exclude-humans: 5 indexed, 4 in files -> mismatch is reported
    res = run(tmp_path, "run", "--max-attempts", "2")
    assert res.returncode == 0, res.stderr
    rows = list(csv.DictReader(open(tmp_path / "state.csv")))
    by_name = {r["name"]: r for r in rows}
    assert by_name["Good"]["status"] == "done"
    assert by_name["Good"]["check"] == "MISMATCH 4/5"
    assert by_name["Bad"]["status"] == "failed" and by_name["Bad"]["attempts"] == "1"
    # second run retries the failed folder once more, then gives up
    run(tmp_path, "run", "--max-attempts", "2")
    run(tmp_path, "run", "--max-attempts", "2")
    rows = list(csv.DictReader(open(tmp_path / "state.csv")))
    assert {r["name"]: r for r in rows}["Bad"]["attempts"] == "2"


def test_exclude_humans_makes_counts_match(tmp_path):
    (tmp_path / "fake_pipeline.py").write_text(FAKE)
    folders = tmp_path / "folders.csv"
    folders.write_text("folder_id,name,source\ngood_dir,Good2,local\n")
    run(tmp_path, "init", "--folders", str(folders))
    run(tmp_path, "run", "--exclude-humans")
    rows = list(csv.DictReader(open(tmp_path / "state.csv")))
    assert rows[0]["check"] == "ok"


FAKE_FULL = textwrap.dedent('''
    import csv, sys
    from pathlib import Path
    Path("argv.txt").write_text(" ".join(sys.argv))
    out = Path("data/outputs"); (out / "by_location").mkdir(parents=True, exist_ok=True)
    def w(p, rows, fields):
        with open(p, "w", newline="") as f:
            d = csv.DictWriter(f, fieldnames=fields); d.writeheader(); d.writerows(rows)
    paths = [f"s/p{i}.jpg" for i in range(3)]
    w(out / "manifest.csv", [{"file_id": f"id{i}", "file_name": f"p{i}.jpg", "local_file_name": f"p{i}.jpg",
                              "local_path": p} for i, p in enumerate(paths)],
      ["file_id", "file_name", "local_file_name", "local_path"])
    w(out / "metadata.csv", [{"local_path": p, "file_id": f"id{i}", "date": "20240101", "time": f"08:0{i}:00"}
                             for i, p in enumerate(paths)], ["local_path", "file_id", "date", "time"])
    w(out / "speciesnet_results.csv",
      [{"filepath": paths[0], "final_label": "human", "is_human": "1", "is_blank": "0", "needs_review": "0"},
       {"filepath": paths[1], "final_label": "blank", "is_human": "0", "is_blank": "1", "needs_review": "0"},
       {"filepath": paths[2], "final_label": "coyote", "is_human": "0", "is_blank": "0", "needs_review": "0"}],
      ["filepath", "final_label", "is_human", "is_blank", "needs_review"])
    w(out / "by_location" / "final_results.csv", [{"Image#": "IMG_0002", "camera_location": "IMG_0002.JPG"}],
      ["Image#", "camera_location"])
    w(out / "by_location" / "excluded_non_animal.csv", [{"Image#": "IMG_0000"}, {"Image#": "IMG_0001"}], ["Image#"])
''')


def test_named_copy_and_drive_limits(tmp_path):
    (tmp_path / "fake_pipeline.py").write_text(FAKE_FULL)
    folders = tmp_path / "folders.csv"
    folders.write_text("folder_id,name,source,expected\nDRIVEID,Site_2024_01_01_Site,drive,3\n"
                       "DRIVE2,Site_2024_02_01_Site,drive,5\n")
    run(tmp_path, "init", "--folders", str(folders))
    res = run(tmp_path, "run")
    assert res.returncode == 0, res.stderr
    argv = (tmp_path / "argv.txt").read_text()
    assert "--max_files 1000000" in argv and "--max_downloads 1000000" in argv
    rows = {r["name"]: r for r in csv.DictReader(open(tmp_path / "state.csv"))}
    assert rows["Site_2024_01_01_Site"]["check"] == "ok"
    assert rows["Site_2024_02_01_Site"]["check"] == "MISSING 3/5 downloaded"   # fewer downloaded than indexed
    folder_out = tmp_path / "work" / "outputs" / "Site_2024_01_01_Site"
    named = list(csv.DictReader(open(folder_out / "Site_2024_01_01_Site_NEEDS_REVIEW.csv")))
    assert [r["camera_location"] for r in named] == ["Site"]   # not the photo file name

FAKE_SKIP = textwrap.dedent('''
    # Mimics the pipeline finding nothing new: exits 0 and writes no outputs.
    from pathlib import Path
    Path("argv.txt").write_text(" ".join(__import__("sys").argv))
''')


def test_previous_folder_outputs_are_never_reused(tmp_path):
    (tmp_path / "fake_pipeline.py").write_text(FAKE_FULL)
    folders = tmp_path / "folders.csv"
    folders.write_text("folder_id,name,source\nA,First,drive\n")
    run(tmp_path, "init", "--folders", str(folders))
    run(tmp_path, "run")
    # second folder: the pipeline "skips" and leaves nothing new behind
    (tmp_path / "fake_pipeline.py").write_text(FAKE_SKIP)
    folders.write_text("folder_id,name,source\nB,Second,drive\n")
    run(tmp_path, "init", "--folders", str(folders))
    run(tmp_path, "run")
    rows = {r["name"]: r for r in csv.DictReader(open(tmp_path / "state.csv"))}
    assert rows["First"]["status"] == "done"
    assert rows["Second"]["status"] == "failed"
    assert "no photos" in rows["Second"]["error"]
    assert "--cache" in (tmp_path / "argv.txt").read_text()


def test_leftover_staging_is_moved_not_deleted(tmp_path):
    (tmp_path / "fake_pipeline.py").write_text(FAKE_FULL)
    leftover = tmp_path / "data" / "staging" / "old" / "IMG_0001.JPG"
    leftover.parent.mkdir(parents=True)
    leftover.write_text("x")
    folders = tmp_path / "folders.csv"
    folders.write_text("folder_id,name,source\nA,First,drive\n")
    run(tmp_path, "init", "--folders", str(folders))
    run(tmp_path, "run")
    moved = list((tmp_path / "data").glob("staging_leftover_*/old/IMG_0001.JPG"))
    assert len(moved) == 1 and not leftover.exists()


def test_repeated_image_numbers_are_counted_separately(tmp_path):
    sys.path.insert(0, str(BACKLOG))
    from runner import image_ids
    p = tmp_path / "r.csv"
    p.write_text("CameraName,DeploymentFolder,Image#,Date,Time,Species\n"
                 "Cam,D,IMG_0001,20240101,08:00:00,coyote\n"
                 "Cam,D,IMG_0001,20240101,08:00:00,deer\n"      # same photo, second species
                 "Cam,D,IMG_0001,20240305,14:10:00,coyote\n")   # counter restarted: a different photo
    assert len(image_ids(p)) == 2


def test_camera_name_from_folder_name():
    sys.path.insert(0, str(BACKLOG))
    from runner import camera_name
    assert camera_name("2020_04_30_Marshtrail") == "Marshtrail"
    assert camera_name("2022_11_09_Marshtrail_missing_pics_use_compressed") == "Marshtrail"
    assert camera_name("2023_03_22_MarshTrail") == "MarshTrail"
