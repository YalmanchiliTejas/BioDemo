#!/bin/bash -l
#SBATCH --job-name=inkling-audit
#SBATCH --account=scholar
#SBATCH --partition=gpu
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gres=gpu:2
#SBATCH --constraint=A40
#SBATCH --cpus-per-task=4
#SBATCH --mem=135G
#SBATCH --time=02:00:00
#SBATCH --output=audit-%j.log

set -eo pipefail
umask 077
cd "$SLURM_SUBMIT_DIR"
module load anaconda
conda activate rl
base=$1
folder=$2
training="$SCRATCH/sievance/training"
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$PWD:$PWD/calibration/src:$training/inkling-py311"
export HF_HOME="$training/hf-cache" HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 USE_HUB_KERNELS=NO
export TMPDIR="$training/tmp" XDG_CACHE_HOME="$training/.cache" TORCH_HOME="$SCRATCH/.cache/torch"
export TRITON_CACHE_DIR="$SCRATCH/.cache/triton" CUDA_CACHE_PATH="$SCRATCH/.cache/cuda"
export OMP_NUM_THREADS=1 TOKENIZERS_PARALLELISM=false PYTORCH_ALLOC_CONF=expandable_segments:True
exec 9>"$folder/worker.lock"
flock -n 9 || exit 0
exec python -u -m backend.Research.training.checkpoint_audit "$folder/snapshots" "$folder/reports" "$base"
