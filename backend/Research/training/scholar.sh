# Shared by train.sh, validate.sh and test.sh. Submit from the BioDemo root.
set -eo pipefail
umask 077
cd "$root"
mode=$1
shift
: "${BASE:?Set BASE to a local model snapshot}" "${DATA:?Set DATA to the dataset directory}"
preview=0
if [[ ${1:-} == --dry-run ]]; then
    preview=1
    shift
fi
if (( $# )); then
    echo "Unexpected arguments. Use environment variables and optional --dry-run." >&2
    exit 2
fi
if (( !preview )); then
    : "${SCRATCH:?Scholar scratch directory required}"
    module load anaconda
    conda activate rl
    export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
    packages=${RL_PACKAGES:-$SCRATCH/sievance/training/rl-py311-v1}
    export PYTHONPATH="$PWD:$PWD/calibration/src:$packages"
    export TMPDIR="$SCRATCH/sievance/training/tmp" TORCH_HOME="$SCRATCH/.cache/torch"
    export TRITON_CACHE_DIR="$SCRATCH/.cache/triton" CUDA_CACHE_PATH="$SCRATCH/.cache/cuda"
    mkdir -p "$TMPDIR"
    export HF_HOME="$SCRATCH/.cache/huggingface" HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
    export USE_HUB_KERNELS=NO
    export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK:-4}" TOKENIZERS_PARALLELISM=false
    python -c 'import torch, transformers, peft, sievance_calibration
from torch.utils.tensorboard import SummaryWriter
if transformers.__version__ not in ("4.57.6","5.27.1") or peft.__version__ != "0.22.0":
    raise SystemExit("Check the rl scratch packages against training/requirements.txt")
if not torch.cuda.is_available():
    raise SystemExit("Submit with sbatch on a GPU node")'
fi
set -u
args=(--model "$BASE" --partitions "$DATA/partitions.json" --device cuda
      --max-steps "${MAX_STEPS:-24}" --context "${CONTEXT:-32768}" --max-tokens "${MAX_TOKENS:-4096}")
if [[ $mode == train ]]; then
    if [[ -n ${COLD_CACHE:-} ]]; then args+=(--cold-cache "$COLD_CACHE"); fi
    method=${METHOD:-curriculum}
    args+=(--method "$method" --rank "${RANK:-8}" --cold-epochs "${COLD_EPOCHS:-1}"
           --bridge-rollouts "${BRIDGE_ROLLOUTS:-8}" --bridge-min-reward "${BRIDGE_MIN_REWARD:-0.5}"
           --group-size "${GROUP_SIZE:-4}" --clip "${CLIP:-0.2}" --epochs "${EPOCHS:-1}")
    case $method in
        cold-start|cold-bridge|curriculum) args+=(--cold-data "$DATA/teachers.jsonl.gz") ;;
        bridge|grpo) args+=(--checkpoint "${ADAPTER:?Set ADAPTER to a previous stage checkpoint}") ;;
        *) echo "Use cold-start, cold-bridge, bridge, grpo or curriculum" >&2; exit 2 ;;
    esac
    case $method in
        bridge|cold-bridge|curriculum) args+=(--bridge-data "$DATA/bridge.jsonl.gz") ;;
    esac
    case $method in
        grpo|curriculum) args+=(--grpo-data "$DATA/grpo.jsonl.gz") ;;
    esac
    if [[ -n ${EXPECTED_STEPS:-} ]]; then args+=(--expected-steps "$EXPECTED_STEPS"); fi
else
    split=test
    if [[ $mode == validate ]]; then split=validation; fi
    args+=(--checkpoint "${ADAPTER:?Set ADAPTER to the frozen checkpoint}" "--$split-data" "$DATA/$split.jsonl")
fi
if (( !preview )); then
    RUN=${RUN:-$SCRATCH/sievance/training/runs/${SLURM_JOB_ID:?Supply RUN or submit with sbatch}}
    if [[ $mode != train ]]; then
        args+=(--output "$RUN/$mode")
        echo "Run directory $RUN/$mode"
        echo "TensorBoard events $RUN/$mode/debugging/tensorboard"
    fi
fi
command=(python -u -m "backend.Research.training.$mode" "${args[@]}")
if (( preview )); then
    printf '%q ' "${command[@]}"
    printf '\n'
    exit 0
fi
if [[ $mode != train ]]; then
    exec "${command[@]}"
fi
