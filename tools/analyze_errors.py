"""Ανάλυση λαθών: σε ποια κατηγορία ανήκει κάθε απάντηση των CSV (ενότητα 9 του results/report.md).

    pip install sqlglot
    PGUSER=imdb_reader PGPASSWORD=... python tools/analyze_errors.py

Διαβάζει μόνο τα CSV του results/ για 5 ρυθμίσεις (nocache, fixed_examples, cosine_verified, bertscore_verified με Qwen, και
nocache με Llama 3.1 8B) και γράφει το results/error_analysis.csv, μία γραμμή ανά ερώτηση και run. Δεν τρέχει τον agent.

Η βάση χρειάζεται μόνο για το είδος του σφάλματος: κάθε SQL που είχε αποτύχει περνά από EXPLAIN, άρα δεν εκτελείται.
Αρκεί και μια κενή βάση με το ίδιο σχήμα:
    createdb imdb_empty && psql imdb_empty -f tools/imdb_empty_schema.sql
    PGDATABASE=imdb_empty PGUSER=... python tools/analyze_errors.py
Με --superhero (βάση superhero) δείχνει μόνο τα είδη σφαλμάτων του results_superhero/.

Οι κανόνες εφαρμόζονται με τη σειρά, και κάθε απάντηση παίρνει μόνο το ΠΡΩΤΟ πρόβλημα που βρίσκεται. Η στήλη
«Second Problem» δείχνει, για το φίλτρο titletype που λείπει, αν βρέθηκε και δεύτερο. Η ταξινόμηση είναι προσεγγιστική.
"""
import argparse
import csv
import json
import logging
import os
import re
import sys
from collections import Counter, defaultdict

import psycopg2
import sqlglot
from sqlglot import exp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from sql_utils import check_read_only_sql, strip_trailing_semicolons  # noqa: E402
from summarize import load_runs  # noqa: E402

logging.getLogger("sqlglot").setLevel(logging.CRITICAL)
QWEN_CONFIGS = ["nocache", "fixed_examples", "cosine_verified", "bertscore_verified"]
CONFIGS = QWEN_CONFIGS + ["nocache_llama3.1-8b"]
# Από αυτές μαζεύονται οι σωστοί κωδικοί. Σταθερή λίστα, ώστε νέα runs στο results/ να μην αλλάζουν την ανάλυση.
ID_CONFIGS = QWEN_CONFIGS + ["cosine_unverified", "bertscore_unverified"]

CORRECT = "Σωστή (strict)"
EXTRA_COLUMNS = "Σωστή μόνο στο lenient (επιπλέον στήλες)"
MISSING_NAME = "Στήλη ή πίνακας που δεν υπάρχει"
OTHER_ERROR = "Άλλο σφάλμα (σύνταξη, σφάλμα εκτέλεσης, καθόλου SQL)"
NO_TITLETYPE = "Λείπει το φίλτρο titletype"
NAME_IN_CODE = "Όνομα σε στήλη που έχει κωδικούς"
WRONG_SOURCE = "Λάθος πίνακας ή στήλη για το ζητούμενο"
SAME_TITLE = "Ομώνυμοι τίτλοι"
WRONG_ROLE = "Λάθος ρόλος συντελεστή"
WRONG_ID = "Λάθος κωδικός ταινίας ή προσώπου"
OTHER = "Άλλο"
CATEGORIES = [CORRECT, EXTRA_COLUMNS, MISSING_NAME, OTHER_ERROR, NO_TITLETYPE, NAME_IN_CODE, WRONG_SOURCE,
              SAME_TITLE, WRONG_ROLE, WRONG_ID, OTHER]

CODE_COLUMNS = {"directors", "writers", "nconst", "tconst", "titleid", "parenttconst", "knownfortitles"}
ID_RE = re.compile(r"\b(?:tt|nm|nn)\d+")


# ---------------- Τι διαβάζει ένα SQL ----------------
def parse(sql):
    try:
        return sqlglot.parse_one(sql.rstrip("; \n"), read="postgres")
    except Exception:  # noqa: BLE001
        return None


def features(tree):
    """Πίνακες, στήλες, κατηγορίες συντελεστών, αριθμοί φίλτρων, και αν ψάχνει όνομα σε στήλη κωδικών."""
    categories, name_in_code = set(), False
    for cond in tree.find_all(exp.EQ, exp.In, exp.Like, exp.ILike):
        col = cond.this
        if not isinstance(col, exp.Column):
            continue
        name = col.name.lower()
        if name == "category":
            categories |= {x.this.strip("%").lower() for x in cond.find_all(exp.Literal) if x.is_string}
        if name in CODE_COLUMNS:
            values = cond.expressions if isinstance(cond, exp.In) else [cond.expression]
            if any(isinstance(v, exp.Literal) and v.is_string and re.search(r"[A-Za-z]{3}", v.this) for v in values):
                name_in_code = True
    literals = list(tree.find_all(exp.Literal))
    return {
        "tree": tree,
        "tables": {t.name.lower() for t in tree.find_all(exp.Table)},
        "columns": {c.name.lower() for c in tree.find_all(exp.Column)},
        "categories": categories,
        "name_in_code": name_in_code,
        "numbers": {x.this for x in literals if not x.is_string and not x.find_ancestor(exp.Limit)}
                   | {x.this for x in literals if x.is_string and re.fullmatch(r"\d+(\.\d+)?", x.this)},
        "limit": bool(tree.args.get("limit")),
    }


def sources(f):
    """Ποιες πληροφορίες διαβάζει το SQL (σκηνοθέτης, βαθμολογία, είδος κ.λπ.)."""
    tables, cols, cats = f["tables"], f["columns"], f["categories"]
    any_principal = "title_principals" in tables and not cats
    s = set()
    if "title_directors" in tables or "directors" in cols or "director" in cats:
        s.add("director")
    if "title_writers" in tables or "writers" in cols or "writer" in cats:
        s.add("writer")
    if cats & {"actor", "actress", "self"} or any_principal:
        s.add("cast")
    s |= {x for x in ("composer", "cinematographer", "producer") if x in cats or any_principal}
    if "title_ratings" in tables:
        s.add("ratings")
    if "title_genres" in tables or "genres" in cols:
        s.add("genre")
    if "primaryprofession" in cols or "name_professions" in tables:
        s.add("profession")
    return s | (cols & {"startyear", "runtimeminutes", "birthyear", "deathyear", "originaltitle"})


def truth_features(sql):
    """Τα features του σωστού SQL, χωρίς τα υποερωτήματα που βρίσκουν μόνο ποιο πρόσωπο ή ταινία εννοείται."""
    tree = parse(sql)
    for sub in list(tree.find_all(exp.Subquery)):
        inner = sub.this.sql().lower()
        if sub.find(exp.Order) and sub.find(exp.Limit) and ("primaryname =" in inner or "primarytitle =" in inner):
            sub.replace(exp.Literal.string("X"))
    return features(parse(tree.sql(dialect="postgres")))


def entities(sql):
    """Ονόματα και τίτλοι που αναφέρει το σωστό SQL."""
    return (set(re.findall(r"primaryname = '((?:[^']|'')*)'", sql)),
            set(re.findall(r"primarytitle = '((?:[^']|'')*)'", sql)))


def known_ids(runs, truth):
    """Σωστοί κωδικοί ανά πρόσωπο ή ταινία, από τις σωστές (lenient) απαντήσεις των ID_CONFIGS."""
    known = defaultdict(set)
    for config in ID_CONFIGS:
        for rows in runs[config].values():
            for r in rows:
                if r["Correct (lenient)"] != "Yes":
                    continue
                names, titles = entities(truth[r["Question ID"]])
                ids = set(ID_RE.findall(r["Final SQL"]))
                people, films = {i for i in ids if i[0] == "n"}, {i for i in ids if i[0] == "t"}
                if len(names) == 1 and len(people) == 1:
                    known[next(iter(names))] |= people
                if len(titles) == 1 and len(films) == 1:
                    known[next(iter(titles))] |= films
    return known


# ---------------- Κατηγορία ----------------
def pg_error(conn, sql):
    """(SQLSTATE, μήνυμα) για SQL που είχε αποτύχει. ('', '') αν το EXPLAIN περνά, δηλαδή απέτυχε στην εκτέλεση."""
    sql = strip_trailing_semicolons(sql)
    problem = check_read_only_sql(sql)
    if problem:
        return "not-select", problem
    try:
        with conn.cursor() as cur:
            cur.execute("EXPLAIN " + sql)
        return "", ""
    except psycopg2.Error as e:
        return e.pgcode, str(e).split("\n")[0]


def classify(row, truth_sql, truth_f, known, error_code):
    """(κατηγορία, βρέθηκε και δεύτερο πρόβλημα;)"""
    if row["Correct (strict)"] == "Yes":
        return CORRECT, None
    if row["Correct (lenient)"] == "Yes":
        return EXTRA_COLUMNS, None
    if row["Status"] == "error":  # 42703 = undefined_column, 42P01 = undefined_table
        return (MISSING_NAME if error_code in ("42703", "42P01") else OTHER_ERROR), None

    sql = row["Final SQL"]
    tree = parse(sql)
    if tree is None:
        return OTHER, None
    f = features(tree)
    if not f["tables"]:  # π.χ. SELECT 'Ridley Scott': σταθερή απάντηση, χωρίς πίνακα
        return WRONG_SOURCE, None
    if f["name_in_code"]:
        return NAME_IN_CODE, None
    missing_numbers = {n for n in truth_f["numbers"] if n != "0"} - f["numbers"]
    missing = sources(truth_f) - sources(f)
    if not truth_f["numbers"] - f["numbers"]:
        missing.discard("startyear")
    if missing:
        return WRONG_SOURCE, None

    names, titles = entities(truth_sql)
    ids = set(ID_RE.findall(sql))
    right_ids = set().union(*(known.get(e, set()) for e in names | titles))
    if ids and len(names | titles) == 1 and right_ids and not ids & right_ids:
        return WRONG_ID, None
    wrong_role = bool(truth_f["categories"] - f["categories"])
    extra_limit = f["limit"] and not truth_f["limit"]
    if "titletype" in truth_f["columns"] and "titletype" not in f["columns"]:
        return NO_TITLETYPE, wrong_role or bool(truth_f["numbers"] - f["numbers"]) or extra_limit
    if wrong_role:
        return WRONG_ROLE, None
    if missing_numbers:
        return OTHER, None
    if titles and not ids and "numvotes" not in f["columns"]:
        return SAME_TITLE, None
    return OTHER, None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--results-dir", default=os.path.join(ROOT, "results"))
    p.add_argument("--out", default=os.path.join(ROOT, "results", "error_analysis.csv"))
    p.add_argument("--superhero", action="store_true", help="μόνο τα είδη σφαλμάτων του results_superhero/")
    args = p.parse_args()

    conn = psycopg2.connect(dbname=os.environ.get("PGDATABASE", "superhero" if args.superhero else "imdb"),
                            host=os.environ.get("PGHOST", "localhost"),
                            options="-c default_transaction_read_only=on"
                                    + ("" if args.superhero else " -c search_path=imdb,public"))
    conn.autocommit = True

    if args.superhero:
        for config, by_run in load_runs(os.path.join(ROOT, "results_superhero")).items():
            for run, rows in by_run.items():
                codes = [pg_error(conn, r["Final SQL"])[0] for r in rows if r["Status"] == "error"]
                print(f"{config} run {run}: {len(codes)} σφάλματα στις {len(rows)}, από αυτά "
                      f"{sum(c in ('42703', '42P01') for c in codes)} με στήλη ή πίνακα που δεν υπάρχει")
        return

    with open(os.path.join(ROOT, "ground_truth.json"), encoding="utf-8") as f:
        truth = json.load(f)
    truth_f = {q: truth_features(sql) for q, sql in truth.items()}
    runs = load_runs(args.results_dir)
    known = known_ids(runs, truth)

    out, counts, second, repeated = [], defaultdict(Counter), Counter(), Counter()
    for config in CONFIGS:
        for run, rows in sorted(runs[config].items()):
            for r in rows:
                q = r["Question ID"]
                code, message = pg_error(conn, r["Final SQL"]) if r["Status"] == "error" else ("", "")
                category, other = classify(r, truth[q], truth_f[q], known, code)
                counts[config][category] += 1
                second[config] += other is False
                if r["Repeated-Query Stop"] == "Yes":
                    repeated[config, "all"] += 1
                    repeated[config, "wrong"] += category != CORRECT
                out.append({"Config": config, "Run": run, "Question ID": q, "Group": r["Group"],
                            "Question": r["Question"], "Status": r["Status"], "Category": category,
                            "Second Problem": "" if other is None else "Yes" if other else "No",
                            "Repeated-Query Stop": r["Repeated-Query Stop"], "Postgres Error": message})
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(out)

    print("| | " + " | ".join(CONFIGS) + " |\n|" + "---|" * (len(CONFIGS) + 1))
    for c in CATEGORIES:
        print(f"| {c} | " + " | ".join(f"{counts[k][c] / len(runs[k]):.1f}" for k in CONFIGS) + " |")
    n = len(runs["nocache"])
    print(f"\nnocache, ανά run: titletype χωρίς δεύτερο πρόβλημα {second['nocache'] / n:.1f}· διακοπή λόγω επανάληψης "
          f"{repeated['nocache', 'all'] / n:.1f}, από αυτές λάθος {repeated['nocache', 'wrong'] / n:.1f}")
    print(f"Γράφτηκε το {args.out} ({len(out)} γραμμές)")


if __name__ == "__main__":
    main()
