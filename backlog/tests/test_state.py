import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import state as st  # noqa: E402


def folders():
    return [
        {"folder_id": "a", "name": "A", "source": "drive"},
        {"folder_id": "b", "name": "B", "source": "drive"},
    ]


def test_roundtrip(tmp_path):
    path = tmp_path / "state.csv"
    rows = []
    assert st.add_folders(rows, folders()) == 2
    st.save_state(path, rows)
    assert [r["folder_id"] for r in st.load_state(path)] == ["a", "b"]


def test_add_folders_skips_known():
    rows = []
    st.add_folders(rows, folders())
    assert st.add_folders(rows, folders()) == 0
    assert len(rows) == 2


def test_missing_file_is_empty(tmp_path):
    assert st.load_state(tmp_path / "nope.csv") == []


def test_interrupted_running_goes_back_to_pending():
    rows = []
    st.add_folders(rows, folders())
    rows[0]["status"] = "running"
    assert st.reset_interrupted(rows) == 1
    assert rows[0]["status"] == "pending"


def test_runnable_respects_max_attempts():
    rows = []
    st.add_folders(rows, folders())
    rows[0].update(status="failed", attempts="3")
    rows[1].update(status="failed", attempts="1")
    assert [r["folder_id"] for r in st.runnable(rows, 3)] == ["b"]


def test_done_is_not_runnable():
    rows = []
    st.add_folders(rows, folders())
    rows[0]["status"] = "done"
    assert [r["folder_id"] for r in st.runnable(rows, 3)] == ["b"]


def test_save_leaves_no_temp_file(tmp_path):
    path = tmp_path / "state.csv"
    st.save_state(path, [])
    assert [p.name for p in tmp_path.iterdir()] == ["state.csv"]