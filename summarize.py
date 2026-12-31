"""Σύνοψη των runs: μέσος όρος και τυπική απόκλιση ανά ρύθμιση
(nocache / cosine_verified / bertscore_verified / cosine_unverified ...).

Κάθε ρύθμιση που βρίσκεται στο results/ μπαίνει αυτόματα ως στήλη: αν τρέξεις αργότερα τις
unverified, ξανατρέχεις μόνο αυτό το script, όχι τα υπόλοιπα runs.

    python summarize.py                    # διαβάζει results/*_run*.csv, γράφει results/summary.md
    python summarize.py --results-dir results --out results/summary.md

Μόνο standard library (δεν χρειάζεται pandas).
"""
from __future__ import annotations

import argparse
import csv
import glob
import os
import re
import statistics
from collections import Counter, defaultdict

_RUN_RE = re.compile(r"^(?P<config>.+)_run(?P<run>\d+)\.csv$")
# <similarity>[_<exact policy>]_<cache policy>[_<μοντέλο>][_<tag>], όπως το φτιάχνει το evaluate.py
_CACHE_CONFIG_RE = re.compile(r"^.+?_(?:un)?verified(?P<suffix>_.+)?$")
_IMDB_ID_RE = re.compile(r"\b(?:tt|nm)\d{7,9}\b")   # ίδιο με sql_utils.imdb_ids


def load_runs(results_dir: str) -> dict[str, dict[int, list[dict]]]:
    runs: dict[str, dict[int, list[dict]]] = defaultdict(dict)
    for path in sorted(glob.glob(os.path.join(results_dir, "*_run*.csv"))):
        m = _RUN_RE.match(os.path.basename(path))
        if not m:
            continue
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if rows:
            runs[m.group("config")][int(m.group("run"))] = rows
    return runs


def fl(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def run_stats(rows: list[dict]) -> dict:
    n = len(rows)
    s = {
        "questions": n,
        "strict": sum(r["Correct (strict)"] == "Yes" for r in rows),
        "lenient": sum(r["Correct (lenient)"] == "Yes" for r in rows),
        "scored": sum(r["Correct (strict)"] != "NA" for r in rows),
        "total_min": sum(fl(r["T_total (s)"]) for r in rows) / 60,
        "mean_s": statistics.fmean(fl(r["T_total (s)"]) for r in rows) if n else 0.0,
        "mean_steps": statistics.fmean(fl(r["ReAct Steps"]) for r in rows) if n else 0.0,
        "step_limit": sum(r["Hit Step Limit"] == "Yes" for r in rows),
        "repeated": sum(r["Repeated-Query Stop"] == "Yes" for r in rows),
        "timeout": sum(r["Ollama Timeout"] == "Yes" for r in rows),
        "unverified_ids": sum(bool(r["Unverified IDs"].strip()) for r in rows),
        # Τελικά SQL που περιέχουν IDs (tt.../nm...) αντί να φιλτράρουν με τίτλο/όνομα, και πόσα από αυτά σωστά.
        "final_with_ids": sum(bool(_IMDB_ID_RE.search(r["Final SQL"])) for r in rows),
        "final_with_ids_correct": sum(bool(_IMDB_ID_RE.search(r["Final SQL"])) and r["Correct (strict)"] == "Yes"
                                      for r in rows),
        "errors": sum(r["Status"] == "error" for r in rows),
        "no_sql": sum(not r["Final SQL"].strip() for r in rows),
        "format_retries": sum(fl(r.get("Format Retries", 0)) > 0 for r in rows),
    }
    for mt, c in Counter(r["Match Type"] for r in rows).items():
        s[f"match:{mt}"] = c
    for g in sorted({r.get("Group", "") for r in rows} - {""}):
        gr = [r for r in rows if r.get("Group") == g]
        s[f"group:{g}:strict"] = sum(r["Correct (strict)"] == "Yes" for r in gr)
        s[f"group:{g}:lenient"] = sum(r["Correct (lenient)"] == "Yes" for r in gr)
        s[f"group:{g}:n"] = len(gr)
    exact = [r for r in rows if r["Match Type"] == "Exact Match"]
    s["exact_correct_strict"] = sum(r["Correct (strict)"] == "Yes" for r in exact)

    # Λάθος SQL που μπήκε στη cache και μετά δόθηκε σε άλλη ερώτηση (reuse ή hint). Το wrong_after_wrong
    # μετρά και ερωτήσεις που ο agent θα έχανε ούτως ή άλλως· για την επίδραση της cache βλ. cache_harm().
    added = [r for r in rows if r["Added To Cache"] == "Yes"]
    s["cache_added"] = len(added)
    s["cache_added_wrong"] = sum(r["Correct (strict)"] != "Yes" for r in added)
    served = [r for r in rows if r.get("Cached Entry Correct", "") in ("Yes", "No", "NA")]
    from_wrong = [r for r in served if r["Cached Entry Correct"] != "Yes"]
    s["served"] = len(served)
    s["served_wrong"] = len(from_wrong)
    s["served_wrong_reused"] = sum(r["Match Type"] == "Exact Match" for r in from_wrong)
    s["wrong_after_wrong"] = sum(r["Correct (strict)"] != "Yes" for r in from_wrong)
    s["served_right_but_wrong"] = sum(r["Cached Entry Correct"] == "Yes" and r["Correct (strict)"] != "Yes"
                                      for r in served)
    return s


def baseline_config(config: str) -> str | None:
    """Η ρύθμιση χωρίς cache με το ίδιο μοντέλο/tag, π.χ. cosine_verified_llama3.1-8b → nocache_llama3.1-8b."""
    m = _CACHE_CONFIG_RE.match(config)
    return "nocache" + (m.group("suffix") or "") if m else None


def cache_harm(rows: list[dict], nocache_rows: list[dict] | None) -> dict:
    """Ερωτήσεις σωστές (strict) χωρίς cache, αλλά λάθος εδώ αφού δόθηκε λάθος SQL από τη cache.

    Exact: το λάθος SQL επαναχρησιμοποιήθηκε αυτούσιο, άρα το λάθος ήρθε από τη cache.
    Hint: το LLM έγραψε δικό του SQL, άρα είναι πιθανή επίδραση και όχι βέβαιη αιτία.
    Κενό dict αν το nocache run λείπει ή δεν έχει όλες τις ερωτήσεις.
    """
    base = {r["Question ID"]: r["Correct (strict)"] for r in nocache_rows or []}
    if any(r["Question ID"] not in base for r in rows):
        return {}
    lost = [r for r in rows if r.get("Cached Entry Correct", "") in ("No", "NA")
            and r["Correct (strict)"] != "Yes" and base[r["Question ID"]] == "Yes"]
    exact = sum(r["Match Type"] == "Exact Match" for r in lost)
    return {"harm": len(lost), "harm_exact": exact, "harm_hint": len(lost) - exact}


def mean_sd(values: list[float], fmt: str = "{:.1f}") -> str:
    if not values:
        return "–"
    m = statistics.fmean(values)
    if len(values) == 1:
        return fmt.format(m) + " (1 run)"
    return f"{fmt.format(m)} ± {fmt.format(statistics.stdev(values))}"


def summarize(runs: dict[str, dict[int, list[dict]]]) -> str:
    configs = sorted(runs, key=lambda c: (c != "nocache", c != "fixed_examples", "unverified" in c, c))
    per = {c: [run_stats(rows) for _, rows in sorted(runs[c].items())] for c in configs}
    for c in configs:
        base = baseline_config(c)
        if base is None:
            continue
        harms = [cache_harm(rows, runs.get(base, {}).get(k)) for k, rows in sorted(runs[c].items())]
        for s, h in zip(per[c], harms):
            # Αν λείπει το nocache έστω για ένα run, η γραμμή μένει «–» αντί για μέσο όρο σε λιγότερα runs.
            s.update(h if all(harms) else dict.fromkeys(("harm", "harm_exact", "harm_hint")))
    out = ["# Σύνοψη αποτελεσμάτων", "",
           "Τιμές: μέσος όρος ± τυπική απόκλιση (δείγματος) ανάμεσα στα runs κάθε ρύθμισης.", ""]

    def table(title: str, metrics: list[tuple[str, str, str]], cols: list[str] | None = None, note: str = ""):
        cols = configs if cols is None else cols
        if not cols:
            return
        out.extend([f"## {title}", ""] + ([note, ""] if note else []) +
                   ["| | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)])
        out.append("| Runs | " + " | ".join(str(len(per[c])) for c in cols) + " |")
        for label, key, fmt in metrics:
            cells = [mean_sd([v for s in per[c] if (v := s.get(key, 0)) is not None], fmt) for c in cols]
            out.append(f"| {label} | " + " | ".join(cells) + " |")
        out.append("")

    n_q = per[configs[0]][0]["questions"] if configs else 0
    table("Ορθότητα και χρόνος", [
        (f"Σωστές (strict) / {n_q}", "strict", "{:.1f}"),
        (f"Σωστές (lenient) / {n_q}", "lenient", "{:.1f}"),
        ("Συνολικός χρόνος (λεπτά)", "total_min", "{:.1f}"),
        ("Μέσος χρόνος ανά ερώτηση (s)", "mean_s", "{:.1f}"),
        ("Μέσα βήματα agent", "mean_steps", "{:.1f}"),
        ("SQL με σφάλμα", "errors", "{:.1f}"),
    ])
    table("Γιατί σταμάτησε ο agent", [
        ("Όριο βημάτων", "step_limit", "{:.1f}"),
        ("Διακοπή λόγω επανάληψης ερωτήματος", "repeated", "{:.1f}"),
        ("Timeout του Ollama", "timeout", "{:.1f}"),
        ("Τελικό SQL με IDs που δεν βρέθηκαν με αναζήτηση τίτλου/ονόματος", "unverified_ids", "{:.1f}"),
        ("Απάντηση χωρίς SQL (ζητήθηκε ξανά)", "format_retries", "{:.1f}"),
        ("Καθόλου SQL στο τέλος", "no_sql", "{:.1f}"),
    ])
    table(f"IDs στο τελικό SQL (/{n_q})", [
        ("Τελικό SQL που περιέχει IDs (tt…/nm…)", "final_with_ids", "{:.1f}"),
        ("…από αυτά σωστά (strict)", "final_with_ids_correct", "{:.1f}"),
    ], note="Ένα τελικό SQL με σταθερά IDs (π.χ. WHERE tconst = 'tt0110912') αντί για φίλτρο με τίτλο/όνομα. "
            "Με τον νέο έλεγχο τα IDs πρέπει να έχουν βρεθεί με αναζήτηση τίτλου/ονόματος.")
    match_types = sorted({k for c in configs for s in per[c] for k in s if k.startswith("match:")})
    table("Τύπος απόφασης της cache (πλήθος ερωτήσεων)",
          [(k.removeprefix("match:"), k, "{:.1f}") for k in match_types] +
          [("Exact Match που ήταν σωστά (strict)", "exact_correct_strict", "{:.1f}")])
    table("Λάθος SQL στη cache και επίδραση στις απαντήσεις", [
        ("SQL που μπήκαν στη cache", "cache_added", "{:.1f}"),
        ("…από αυτά με λάθος αποτέλεσμα", "cache_added_wrong", "{:.1f}"),
        ("Ερωτήσεις που πήραν SQL από τη cache (reuse ή hint)", "served", "{:.1f}"),
        ("…από λάθος καταχώριση της cache", "served_wrong", "{:.1f}"),
        ("…από λάθος καταχώριση, ως Exact reuse (χωρίς LLM)", "served_wrong_reused", "{:.1f}"),
        ("Λάθος απάντηση μετά από λάθος καταχώριση (και όσες ήταν λάθος και χωρίς cache)", "wrong_after_wrong", "{:.1f}"),
        ("Σωστές χωρίς cache, λάθος μετά από λάθος καταχώριση", "harm", "{:.1f}"),
        ("…από Exact reuse (το λάθος διαδόθηκε)", "harm_exact", "{:.1f}"),
        ("…από hint (πιθανή επίδραση)", "harm_hint", "{:.1f}"),
        ("Σωστή καταχώριση αλλά λάθος απάντηση", "served_right_but_wrong", "{:.1f}"),
    ], cols=[c for c in configs if not c.startswith(("nocache", "fixed_examples"))],
        note="Με verified cache οι λάθος καταχωρίσεις πρέπει να είναι 0· η unverified δείχνει τι θα γινόταν χωρίς τον έλεγχο. "
             "Οι τρεις γραμμές «Σωστές χωρίς cache…» συγκρίνουν κάθε ερώτηση (strict) με το nocache run που έχει τον ίδιο "
             "αριθμό. Σε Exact reuse το λάθος SQL δόθηκε αυτούσιο. Σε hint το LLM έγραψε δικό του SQL, οπότε μέρος της "
             "διαφοράς μπορεί να είναι διακύμανση ανάμεσα στα runs.")
    groups = sorted({k.split(":")[1] for c in configs for s in per[c] for k in s if k.startswith("group:")})
    if groups:
        rows = []
        for g in groups:
            n = per[configs[0]][0].get(f"group:{g}:n", 0)
            rows.append((f"Ομάδα {g} strict / {n}", f"group:{g}:strict", "{:.1f}"))
            rows.append((f"Ομάδα {g} lenient / {n}", f"group:{g}:lenient", "{:.1f}"))
        table("Ορθότητα ανά ομάδα ερωτήσεων", rows)
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--results-dir", default="results")
    p.add_argument("--out", default=None)
    args = p.parse_args()
    runs = load_runs(args.results_dir)
    if not runs:
        raise SystemExit(f"Δεν βρέθηκαν αρχεία *_run*.csv στο {args.results_dir}")
    text = summarize(runs)
    out = args.out or os.path.join(args.results_dir, "summary.md")
    with open(out, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(text)
    print(f"\n(γράφτηκε στο {out})")


if __name__ == "__main__":
    main()
