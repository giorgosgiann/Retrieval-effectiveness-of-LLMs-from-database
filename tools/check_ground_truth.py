"""Τρέχει όλα τα ground-truth SQL στην πραγματική βάση και δείχνει ποια δίνουν κενό ή σφάλμα.

    PGUSER=imdb_reader PGPASSWORD=... python tools/check_ground_truth.py

Μια ερώτηση με κενό ground truth βαθμολογείται NA, άρα αξίζει να διορθωθεί (π.χ. ο τίτλος
γράφεται αλλιώς στο IMDb) στο tools/build_benchmark.py πριν από το πείραμα.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from evaluate import FINAL_MAX_ROWS, execute_sql, load_json  # noqa: E402


def main():
    gt = load_json("ground_truth.json")
    meta = load_json("benchmark_meta.json")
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
