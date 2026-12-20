#!/bin/bash -l
#SBATCH --job-name=sievance-validate
#SBATCH --account=scholar
#SBATCH --partition=gpu
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=6
#SBATCH --mem=64G
#SBATCH --time=04:00:00
#SBATCH --output=sievance-%x-%j.log

set -eo pipefail
root=${SLURM_SUBMIT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}
source "$root/backend/Research/training/scholar.sh" validate "$@"
