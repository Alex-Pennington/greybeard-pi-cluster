#!/bin/bash
#SBATCH --array=0-63%4
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=128M
#SBATCH --time=00:05:00
#SBATCH --requeue
set -eu
cd "$SLURM_SUBMIT_DIR"
exec python3 pilot.py run "${1:?run directory}" "$SLURM_ARRAY_TASK_ID"
