#!/bin/bash -l
#SBATCH --job-name=sievance-train
#SBATCH --account=scholar
#SBATCH --partition=gpu
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=6
#SBATCH --mem=64G
#SBATCH --time=04:00:00
#SBATCH --signal=B:USR1@240
#SBATCH --requeue
#SBATCH --open-mode=append
#SBATCH --output=sievance-%x-%j.log

set -eo pipefail
root=${SLURM_SUBMIT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}
source "$root/backend/Research/training/scholar.sh" train "$@"

# Keep all attempts under one stable job ID across scontrol requeue.
mkdir -p "$RUN/attempts"
RUN=$(cd "$RUN" && pwd -P)
exec 9>"$RUN/training.lock"
flock -n 9 || { echo "Another trainer owns $RUN" >&2; exit 1; }
if [[ -e $RUN/train && ! -L $RUN/train ]]; then
    echo "Use a fresh RUN and set RESUME_FROM to the old debugging/latest.pt" >&2
    exit 1
fi
resume=${RESUME_FROM:-}
attempt=0
stalled=0
for previous in "$RUN"/attempts/[0-9]*; do
    [[ -d $previous ]] || continue
    attempt=$((10#${previous##*/}))
    if [[ -f $previous/result.json ]]; then
        echo "Training already complete in $previous"
        exit 0
    fi
    if [[ -s $previous/debugging/latest.pt ]]; then
        resume=$previous/debugging/latest.pt
        stalled=0
    else
        stalled=$((stalled+1))
    fi
done

pause=0
trap 'pause=1' USR1
trap 'if [[ -n ${child:-} ]]; then kill -TERM "$child" 2>/dev/null || true; fi; exit 143' TERM INT
while (( stalled < 3 )); do
    attempt=$((attempt+1))
    printf -v output '%s/attempts/%06d' "$RUN" "$attempt"
    options=(--output "$output")
    if [[ -n $resume ]]; then
        test -s "$resume" || { echo "Missing checkpoint $resume" >&2; exit 1; }
        options+=(--resume-from "$resume")
    fi
    ln -sfn "$output" "$RUN/train"
    echo "Attempt $attempt in $output, starting from ${resume:-base model}"
    echo "TensorBoard events $output/debugging/tensorboard"
    "${command[@]}" "${options[@]}" &
    child=$!
    status=0
    wait "$child" || status=$?
    if (( pause )); then
        # The Slurm warning interrupts wait. Finish the current update if possible.
        if [[ -d $output ]]; then touch "$output/pause"; fi
        deadline=$((SECONDS+120))
        while kill -0 "$child" 2>/dev/null && (( SECONDS < deadline )); do sleep 2; done
    fi
    if [[ -f $output/result.json ]]; then
        echo "Training complete in $RUN/train"
        exit 0
    fi
    if [[ $status == 78 ]]; then
        echo "Checkpoint failed promotion checks. See $output/audit-before-*/promotion.json" >&2
        exit 78
    fi
    if (( pause )); then
        echo "Wall time approaching. Requeueing job $SLURM_JOB_ID."
        scontrol requeue "$SLURM_JOB_ID"
        exit 0
    fi
    child=
    if [[ -s $output/debugging/latest.pt ]]; then
        resume=$output/debugging/latest.pt
        stalled=0
    else
        stalled=$((stalled+1))
    fi
    echo "Trainer exited ($status) before completion. Attempts without a new checkpoint: $stalled" >&2
    if (( stalled < 3 )); then sleep 10; fi
done
echo "Stopped after three consecutive attempts without a new checkpoint." >&2
exit 1
