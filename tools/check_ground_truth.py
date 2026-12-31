"""Τρέχει όλα τα ground-truth SQL στην πραγματική βάση και δείχνει ποια δίνουν κενό ή σφάλμα.

    PGUSER=imdb_reader PGPASSWORD=... python tools/check_ground_truth.py
    PGUSER=imdb_reader PGPASSWORD=... python tools/check_ground_truth.py --examples fixed_examples.json

Μια ερώτηση με κενό ground truth βαθμολογείται NA, άρα αξίζει να διορθωθεί (π.χ. ο τίτλος
γράφεται αλλιώς στο IMDb) στο tools/build_benchmark.py πριν από το πείραμα.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from evaluate import FINAL_MAX_ROWS, execute_sql, load_json  # noqa: E402


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ground-truth", default="ground_truth.json")
    p.add_argument("--meta", default="benchmark_meta.json")
    p.add_argument("--examples", help="έλεγχος των σταθερών παραδειγμάτων (fixed_examples.json) αντί για το benchmark")
    args = p.parse_args()
    if args.examples:
        with open(args.examples, encoding="utf-8") as f:
            meta = {str(i): e for i, e in enumerate(json.load(f), start=1)}
        gt = {k: e["sql"] for k, e in meta.items()}
    else:
        gt = load_json(args.ground_truth)
        meta = load_json(args.meta)
    bad = 0
    for k in sorted(gt, key=int):
        t0 = time.perf_counter()
        res = execute_sql(gt[k], FINAL_MAX_ROWS)
        dt = time.perf_counter() - t0
        q = meta.get(k, {}).get("question", "")
        if not res["ok"]:
            bad += 1
            print(f"ERROR {k:>3} {q}\n      {res['error']}")
        elif not res["rows"] or res["rows"] == [(None,)]:
            bad += 1
            print(f"EMPTY {k:>3} {q}")
        else:
            print(f"ok    {k:>3} {len(res['rows']):>4} rows {dt:6.2f}s  {str(res['rows'][:2])[:70]}")
    print(f"\n{bad} ερωτήσεις χρειάζονται έλεγχο.")


if __name__ == "__main__":
    main()
