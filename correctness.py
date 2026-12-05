"""Έλεγχος ορθότητας (execution accuracy) ανά ΓΡΑΜΜΗ, σε δύο εκδοχές.

Συγκρίνουμε το αποτέλεσμα του agent με το αποτέλεσμα του ground-truth SQL.
Κάθε γραμμή γίνεται ένα multiset κανονικοποιημένων τιμών (η σειρά των στηλών δεν μετράει,
ούτε η σειρά των γραμμών). Τα strings ΔΕΝ σπάνε σε κόμματα, άρα τίτλοι όπως
"The Good, the Bad and the Ugly" μένουν ακέραιοι.

strict  : ίδιος αριθμός γραμμών, και κάθε γραμμή του ground truth αντιστοιχεί σε μία
          ΔΙΑΦΟΡΕΤΙΚΗ γραμμή του agent με ΑΚΡΙΒΩΣ τις ίδιες τιμές (καμία επιπλέον στήλη).
lenient : ίδιος αριθμός γραμμών, και κάθε γραμμή του ground truth περιέχεται σε μία
          ΔΙΑΦΟΡΕΤΙΚΗ γραμμή του agent (επιτρέπονται επιπλέον στήλες, π.χ. ο agent
          επιστρέφει τίτλο ΚΑΙ έτος όταν ζητήθηκε μόνο ο τίτλος).

Και στις δύο εκδοχές οι τιμές μιας γραμμής του ground truth πρέπει να βρίσκονται στην
ΙΔΙΑ γραμμή του agent: τιμές από διαφορετικές γραμμές δεν μπορούν πια να «συνδυαστούν».

Αποτελέσματα: "Yes", "No", ή "NA" (το ground truth λείπει, αποτυγχάνει ή είναι κενό).
Το "NA" δίνεται με τον ίδιο τρόπο είτε το SQL του agent έτρεξε είτε όχι.
"""
from __future__ import annotations

import datetime as _dt
import re
import sys
from collections import Counter
from decimal import Decimal

NUMBER_DECIMALS = 2
_NUMERIC_STR_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)$")


def _norm_number(f: float) -> str:
    if float(f).is_integer():
        return str(int(f))
    return f"{round(float(f), NUMBER_DECIMALS):.{NUMBER_DECIMALS}f}".rstrip("0").rstrip(".")


def norm_value(v) -> str:
    """Κανονικοποίηση μίας τιμής σε string για σύγκριση."""
    if v is None:
        return "<null>"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (float, Decimal)):
        return _norm_number(float(v))
    if isinstance(v, (_dt.date, _dt.datetime)):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(norm_value(x) for x in v) + "]"
    s = str(v).strip()
    if _NUMERIC_STR_RE.match(s):  # π.χ. startyear αποθηκευμένο ως text
        return _norm_number(float(s))
    return s.casefold()


def norm_row(row) -> Counter:
    return Counter(norm_value(v) for v in row)


def _row_equal(gt: Counter, gen: Counter) -> bool:
    return gt == gen


def _row_contained(gt: Counter, gen: Counter) -> bool:
    return all(gen[k] >= n for k, n in gt.items())


def _perfect_matching(gt_rows: list[Counter], gen_rows: list[Counter], fits) -> bool:
    """Υπάρχει αντιστοίχιση ένα-προς-ένα όπου κάθε γραμμή GT ταιριάζει σε διαφορετική γραμμή agent;

    Bipartite matching με augmenting paths (Kuhn). Τα μεγέθη εδώ είναι μικρά (<= 1000).
    """
    # ομαδοποίηση ίδιων γραμμών για ταχύτητα
    gen_keys: dict = {}
    for r in gen_rows:
        key = frozenset(r.items())
        gen_keys.setdefault(key, [r, 0])[1] += 1
    gen_list = list(gen_keys.values())          # [Counter, πλήθος]
    adj = [[j for j, (g, _) in enumerate(gen_list) if fits(gt, g)] for gt in gt_rows]
    if any(not a for a in adj):
        return False
    assigned: dict[int, list[int]] = {j: [] for j in range(len(gen_list))}

    def try_assign(i, visited):
        for j in adj[i]:
            if j in visited:
                continue
            visited.add(j)
            if len(assigned[j]) < gen_list[j][1]:
                assigned[j].append(i)
                return True
            for k, other in enumerate(assigned[j]):
                if try_assign(other, visited):
                    assigned[j][k] = i
                    return True
        return False

    old_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(old_limit, 4 * len(gt_rows) + 100))
    try:
        return all(try_assign(i, set()) for i in range(len(gt_rows)))
    finally:
        sys.setrecursionlimit(old_limit)


def compare_rows(gt_rows, gen_rows) -> dict:
    """Επιστρέφει {'strict': bool, 'lenient': bool}."""
    gt = [norm_row(r) for r in gt_rows]
    gen = [norm_row(r) for r in gen_rows]
    if len(gt) != len(gen):
        return {"strict": False, "lenient": False}
    lenient = _perfect_matching(gt, gen, _row_contained)
    strict = lenient and _perfect_matching(gt, gen, _row_equal)
    return {"strict": strict, "lenient": lenient}


def judge(gt_result: dict | None, gen_result: dict) -> dict:
    """Βαθμολόγηση μίας ερώτησης.

    gt_result / gen_result: {'ok': bool, 'rows': list, ...} όπως τα επιστρέφει το execute_sql.
    gt_result=None σημαίνει ότι δεν υπάρχει ground truth.
    """
    if gt_result is None or not gt_result.get("ok") or not gt_result.get("rows"):
        return {"strict": "NA", "lenient": "NA"}
    if not gen_result.get("ok"):
        return {"strict": "No", "lenient": "No"}
    res = compare_rows(gt_result["rows"], gen_result["rows"])
    return {k: ("Yes" if v else "No") for k, v in res.items()}
