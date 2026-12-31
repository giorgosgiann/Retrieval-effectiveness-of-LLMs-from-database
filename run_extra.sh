#!/usr/bin/env bash
# Νέα πειράματα, 3 runs το καθένα. Δεν αγγίζουν τα υπάρχοντα αποτελέσματα.
#   ./run_extra.sh fixed         χωρίς cache, 5 σταθερά σωστά παραδείγματα σε κάθε ερώτηση
#   ./run_extra.sh superhero     δεύτερη βάση: Superhero του BIRD (52 ερωτήσεις), χωρίς cache -> results_superhero/
#   ./run_extra.sh superhero-cache   Superhero με verified cache: πρώτα cosine, μετά BERTScore
#                                (ή ένα από τα δύο: superhero-cosine, superhero-bertscore)
#   ./run_extra.sh superhero-fixed   Superhero χωρίς cache, 5 σταθερά παραδείγματα (bird_superhero/fixed_examples.json)
#   ./run_extra.sh superhero-unverified   Superhero με unverified cache: πρώτα cosine, μετά BERTScore
#   ./run_extra.sh llama         Llama χωρίς cache
#   ./run_extra.sh llama-cache   Llama με cosine verified cache
#   LIMIT=5 ./run_extra.sh fixed    γρήγορη δοκιμή, 1 run με 5 ερωτήσεις -> results_smoke/
#
# Αν διακοπεί, ξαναδίνεις την ίδια εντολή: τα runs που έχουν τελειώσει δεν ξανατρέχουν
# (όποιο έμεινε στη μέση ξεκινά από την αρχή).
set -euo pipefail
cd "$(dirname "$0")"
RUNS="${RUNS:-3}"
LIMIT="${LIMIT:-}"
LLAMA="${LLAMA:-llama3.1:8b}"
SLUG="$(printf '%s' "${LLAMA%:latest}" | tr -cs 'A-Za-z0-9_.' '-')"
DIR=results

if [ "${1:-}" = superhero-cache ]; then
  ./run_extra.sh superhero-cosine
  exec ./run_extra.sh superhero-bertscore
fi
if [ "${1:-}" = superhero-unverified ]; then
  ./run_extra.sh superhero-cosine-unverified
  exec ./run_extra.sh superhero-bertscore-unverified
fi

case "${1:-}" in
  fixed)       CONFIG=fixed_examples;            set -- --mode fixed ;;
  llama)       CONFIG="nocache_$SLUG";           set -- --mode nocache --model "$LLAMA" ;;
  llama-cache) CONFIG="cosine_verified_$SLUG";   set -- --similarity cosine --model "$LLAMA" ;;
  superhero|superhero-fixed|superhero-cosine|superhero-bertscore|superhero-cosine-unverified|superhero-bertscore-unverified)
               # Η cache κάθε run είναι δικό της αρχείο στο results_superhero/cache/ και ξεκινά άδεια:
               # δεν ανακατεύεται με την cache του IMDb. Όρια και guard είναι ίδια με του IMDb.
               DIR=results_superhero
               export PGDATABASE=superhero
               case "$1" in
                 superhero) CONFIG=nocache; set -- --mode nocache ;;
                 superhero-fixed) CONFIG=fixed_examples; set -- --mode fixed --examples bird_superhero/fixed_examples.json ;;
                 *) SIM="${1#superhero-}"; POLICY=verified
                    case "$SIM" in *-unverified) SIM="${SIM%-unverified}"; POLICY=unverified ;; esac
                    CONFIG="${SIM}_${POLICY}"; set -- --similarity "$SIM" --cache-policy "$POLICY" ;;
               esac
               set -- "$@" --db-label superhero --questions bird_superhero/questions.txt \
                      --ground-truth bird_superhero/ground_truth.json --meta bird_superhero/meta.json ;;
  *) echo "Χρήση: ./run_extra.sh fixed|superhero|superhero-cache|superhero-fixed|superhero-unverified|llama|llama-cache" >&2; exit 1 ;;
esac

if [ -n "$LIMIT" ]; then
  DIR="results_smoke/$DIR"; RUNS=1
  set -- "$@" --limit "$LIMIT"
fi

# Στο Mac: να μην κοιμηθεί ο υπολογιστής όσο τρέχει.
if command -v caffeinate >/dev/null; then caffeinate -i -w $$ & fi

for run in $(seq 1 "$RUNS"); do
  if [ -z "$LIMIT" ] && [ -f "$DIR/${CONFIG}_run${run}.meta.json" ]; then
    echo "Το run $run ($CONFIG) έχει ήδη τελειώσει, το προσπερνώ."
    continue
  fi
  python evaluate.py "$@" --runs 1 --first-run "$run" --results-dir "$DIR"
done
python summarize.py --results-dir "$DIR"
