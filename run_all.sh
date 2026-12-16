#!/usr/bin/env bash
# Κύριο πείραμα: βαθμονόμηση ορίων (αν δεν έχει γίνει), μετά κάθε ρύθμιση RUNS φορές (προεπιλογή 3):
# χωρίς cache, cache cosine (verified), cache BERTScore (verified). Στο τέλος σύνοψη.
#   ./run_all.sh
#   RUNS=5 ./run_all.sh
#
# Μόνο unverified cache (δεν ξανατρέχει τα παραπάνω· το summarize.py τα βάζει όλα μαζί):
#   ./run_all.sh unverified
# Και τα τρία (χωρίς cache, verified, unverified):
#   ./run_all.sh all
set -euo pipefail
RUNS="${RUNS:-3}"
POLICY="${1:-verified}"
case "$POLICY" in
  verified|unverified|all) ;;
  *) echo "Χρήση: ./run_all.sh [verified|unverified|all]" >&2; exit 1 ;;
esac

for sim in cosine bertscore; do
  if [ ! -f "thresholds_${sim}.json" ]; then
    python tune_thresholds.py --similarity "$sim"
  fi
done

if [ "$POLICY" != "unverified" ]; then
  python evaluate.py --mode nocache --runs "$RUNS"
  python evaluate.py --similarity cosine --cache-policy verified --runs "$RUNS"
  python evaluate.py --similarity bertscore --cache-policy verified --runs "$RUNS"
fi
if [ "$POLICY" != "verified" ]; then
  python evaluate.py --similarity cosine --cache-policy unverified --runs "$RUNS"
  python evaluate.py --similarity bertscore --cache-policy unverified --runs "$RUNS"
fi
python summarize.py
