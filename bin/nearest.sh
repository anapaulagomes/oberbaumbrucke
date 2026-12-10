#!/bin/bash
#SBATCH --job-name=nearest
#SBATCH --cpus-per-task=16
#SBATCH --mem=64G
#SBATCH --time=4:00:00
#SBATCH --output=log_nearest_%j.out
#SBATCH --error=log_nearest_%j.err
source .venv/bin/activate

OUTPUT_DIR=${RESULTS_DIR:-results}/nearest
mkdir -p "$OUTPUT_DIR"
for VERSION in icd-10-gm icd-10-cm cid-10-bra; do
  uv run oberbaum graph nearest "$VERSION" "$OUTPUT_DIR"
done
