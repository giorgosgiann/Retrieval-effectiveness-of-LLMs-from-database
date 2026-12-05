#!/usr/bin/env bash
# Κύριο πείραμα: βαθμονόμηση ορίων (αν δεν έχει γίνει), μετά κάθε ρύθμιση RUNS φορές (προεπιλογή 3):
# χωρίς cache, cache cosine (verified), cache BERTScore (verified). Στο τέλος σύνοψη.
#   ./run_all.sh
#   RUNS=5 ./run_all.sh
#
# Προαιρετικό, όποτε θέλεις (δεν ξανατρέχει τα παραπάνω· το summarize.py τα βάζει όλα μαζί):
#   ./run_all.sh unverified
set -euo pipefail
RUNS="${RUNS:-3}"
POLICY="${1:-verified}"

for sim in cosine bertscore; do
  if [ ! -f "thresholds_${sim}.json" ]; then
    python tune_thresholds.py --similarity "$sim"
  fi
done

if [ "$POLICY" = "verified" ]; then
  python evaluate.py --mode nocache --runs "$RUNS"
  python evaluate.py --similarity cosine --cache-policy verified --runs "$RUNS"
  python evaluate.py --similarity bertscore --cache-policy verified --runs "$RUNS"
elif [ "$POLICY" = "unverified" ]; then
  python evaluate.py --similarity cosine --cache-policy unverified --runs "$RUNS"
  python evaluate.py --similarity bertscore --cache-policy unverified --runs "$RUNS"
else
  echo "Χρήση: ./run_all.sh [verified|unverified]" >&2; exit 1
fi
python summarize.py
