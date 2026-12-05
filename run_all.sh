#!/usr/bin/env bash
# Όλο το πείραμα: κάθε ρύθμιση RUNS φορές (προεπιλογή 3), με και χωρίς cache, και σύνοψη.
#   RUNS=5 ./run_all.sh
#   EXTRA="--exact-policy reuse" ./run_all.sh   # η αρχική πολιτική, για σύγκριση
set -euo pipefail
RUNS="${RUNS:-3}"
EXTRA="${EXTRA:-}"

python evaluate.py --mode nocache --runs "$RUNS" $EXTRA
python evaluate.py --similarity cosine --runs "$RUNS" $EXTRA
python evaluate.py --similarity bertscore --runs "$RUNS" $EXTRA
python summarize.py
