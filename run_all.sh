#!/usr/bin/env bash
# Όλο το πείραμα: βαθμονόμηση ορίων (αν δεν έχει γίνει), μετά κάθε ρύθμιση RUNS φορές
# (προεπιλογή 3): χωρίς cache, cache cosine, cache BERTScore. Στο τέλος σύνοψη.
#   RUNS=5 ./run_all.sh
set -euo pipefail
RUNS="${RUNS:-3}"

for sim in cosine bertscore; do
  if [ ! -f "thresholds_${sim}.json" ]; then
    python tune_thresholds.py --similarity "$sim"
  fi
done

python evaluate.py --mode nocache --runs "$RUNS"
python evaluate.py --similarity cosine --runs "$RUNS"      # όρια από thresholds_cosine.json
python evaluate.py --similarity bertscore --runs "$RUNS"   # όρια από thresholds_bertscore.json
python summarize.py
