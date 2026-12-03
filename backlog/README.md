# Backlog runner

Runs the existing pipeline on the camera-trap backlog, one SD-card folder at a time.
It runs in the terminal (there is no UI). It does not change the pipeline and never deletes photos.

## 1. Set up (once)

From the repo root (`UCI-NATURE/`), with Python 3.11 or 3.12:

    python3.11 -m venv .venv311
    source .venv311/bin/activate          # Windows: .\.venv311\Scripts\Activate.ps1
    pip install -r requirements/requirements.ml.lock.txt pytest

Put the service account key at `secrets/inf191a-uci-nature-sa.json`.

**NVIDIA GPU (Windows/Linux) only:** the default torch is CPU-only, so replace it:

    pip install torch==2.10.0 torchvision==0.25.0 --index-url https://download.pytorch.org/whl/cu128

Check the GPU. Mac should print `mps: True`, NVIDIA should print `cuda: True`:

    python -c "import torch; print('cuda:', torch.cuda.is_available(), 'mps:', torch.backends.mps.is_available())"

## 2. Test

    python -m pytest backlog/tests -q

Then try one folder for real (step 3 with `--limit 1`) and check its results before running the rest.

## 3. Run

    python scripts/pipeline/build_index.py --out data/outputs/backlog_index.csv --max_files 1000000 --resume
    python backlog/index_sheets.py --index data/outputs/backlog_index.csv --runner-folders backlog/folders.csv --site Marshtrail
    python backlog/runner.py init --folders backlog/folders.csv
    python backlog/runner.py run --limit 1
    python backlog/runner.py run
    python backlog/runner.py status

1. `build_index.py` lists every photo in the Drive.
2. `index_sheets.py` finds the folders with no DONE/COMPLETED review sheet and writes them to `backlog/folders.csv`.
3. `init` adds those folders to `backlog/state.csv`.
4. `run` processes them. Stop it any time with Ctrl+C; the next `run` continues where it stopped.
   A failed folder is retried on the next `run`, up to 3 times. `retry-failed` gives failed folders 3 more tries.
5. `status` shows done/failed folders and any count problems.

Keep the computer awake while it runs (Mac: `caffeinate -i python backlog/runner.py run`).

## Results

- `backlog/outputs/<folder>/<folder>_NEEDS_REVIEW.csv`: the results for review. Rename to `_DONE` after review.
- `backlog/state.csv`: status of every folder. `check` is `ok`, or `MISSING`/`MISMATCH` if photos were lost.
- `backlog/logs/`: one log per folder, plus `runner.log`.
