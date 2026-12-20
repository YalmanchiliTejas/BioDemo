"""Exercise the real Bash supervisor without a GPU or submitting jobs."""
import os
from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize("mode", ["crash", "warning", "stuck"])
def test_training_supervisor(tmp_path, mode):
    scripts = tmp_path/"backend/Research/training"
    scripts.mkdir(parents=True)
    job = Path(__file__).resolve().parents[1]/"train.sh"
    (scripts/"scholar.sh").write_text("""
set -u
command=(bash "$root/fake-trainer")
function flock { return 0; }
function sleep { command sleep 0.05; }
function scontrol { echo "$@" > "$RUN/requeued"; }
""")
    (tmp_path/"fake-trainer").write_text("""
set -eu
test "$1" = --output
mkdir -p "$2/debugging"
if [[ $MODE == stuck ]]; then exit 1; fi
if [[ $2 == */000001 ]]; then
    echo saved > "$2/debugging/latest.pt"
    if [[ $MODE == warning ]]; then
        kill -USR1 "$PPID"
        for ((n=0;n<80;n++)); do
            if [[ -e $2/pause ]]; then exit 75; fi
            sleep 0.02
        done
        exit 2
    fi
    exit 1
fi
test "$3" = --resume-from
test "$(cat "$4")" = saved
echo '{}' > "$2/result.json"
""")
    run = tmp_path/"run"
    def launch():
        return subprocess.run(["bash", str(job)], timeout=10, cwd=tmp_path, capture_output=True,
                              env=dict(os.environ, RUN=str(run), SLURM_JOB_ID="432",
                                       MODE=mode, SLURM_SUBMIT_DIR=str(tmp_path)))

    first = launch()
    if mode == "stuck":
        assert first.returncode != 0
        assert len(list((run/"attempts").iterdir())) == 3
        return
    assert first.returncode == 0, first.stderr
    if mode == "warning":
        assert (run/"requeued").read_text().strip() == "requeue 432"
        assert (run/"train/pause").exists()
        assert launch().returncode == 0
    assert (run/"train/result.json").is_file()
    assert launch().returncode == 0
    assert len(list((run/"attempts").iterdir())) == 2
