"""Tests χωρίς βάση και χωρίς LLM:  python -m pytest -q"""
import json
import os
from decimal import Decimal

import pytest

import cache_guard
from correctness import compare_rows, judge
from sql_utils import check_read_only_sql, extract_sql, first_statement, is_name_search, unverified_ids

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------- extract_sql ----------------
def test_extract_semicolon_inside_string_is_kept():
    text = "```sql\nSELECT * FROM imdb.title_basics WHERE primarytitle = 'Hello; World';\n```"
    assert extract_sql(text) == "SELECT * FROM imdb.title_basics WHERE primarytitle = 'Hello; World'"


def test_extract_with_recursive_and_column_list():
    sql = ("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 3) SELECT x FROM n")
    assert extract_sql(f"```sql\n{sql};\n```") == sql
    cte = "WITH t (a, b) AS (SELECT 1, 2) SELECT a FROM t"
    assert extract_sql(f"Here is the query:\n{cte}") == cte


def test_extract_lowercase_cte_in_fence_keeps_cte():
    sql = "with t as (SELECT 1 AS a) select a from t"
    assert extract_sql(f"```sql\n{sql}\n```") == sql


def test_extract_prose_with_apostrophe_and_verb_select():
    text = "Here's what I'll select for you:\nSELECT primarytitle FROM imdb.title_basics LIMIT 1;"
    assert extract_sql(text) == "SELECT primarytitle FROM imdb.title_basics LIMIT 1"


def test_extract_no_sql():
    assert extract_sql("I could not find it.") == ""


def test_first_statement_ignores_comments_and_dollar_quotes():
    assert first_statement("SELECT 1 -- a;b\n; SELECT 2") == "SELECT 1 -- a;b\n"
    assert first_statement("SELECT $$a;b$$; DROP") == "SELECT $$a;b$$"


# ---------------- read-only guard ----------------
@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "WITH t AS (SELECT 1) SELECT * FROM t",
    "SELECT * FROM imdb.title_basics WHERE primarytitle = 'Delete; Drop Table'",
    "select 1;",
])
def test_read_only_allows(sql):
    assert check_read_only_sql(sql) is None


@pytest.mark.parametrize("sql", [
    "DELETE FROM imdb.title_basics",
    "WITH x AS (DELETE FROM imdb.title_basics RETURNING *) SELECT * FROM x",
    "SELECT set_config('default_transaction_read_only', 'off', false)",
    "SELECT 1; SELECT 2",
    "SELECT 1; DROP TABLE imdb.title_basics",
    "SELECT * FROM imdb.title_basics FOR UPDATE",
    "SELECT pg_sleep(100)",
    "",
])
def test_read_only_blocks(sql):
    assert check_read_only_sql(sql) is not None


def test_all_ground_truth_passes_guard_and_extract():
    with open(os.path.join(ROOT, "ground_truth.json"), encoding="utf-8") as f:
        gt = json.load(f)
    assert len(gt) == 200
    for k, sql in gt.items():
        assert check_read_only_sql(sql) is None, k
        assert extract_sql(f"```sql\n{sql};\n```") == sql, k


# ---------------- IDs ----------------
def test_unverified_ids():
    sql = "SELECT * FROM imdb.title_basics WHERE tconst IN ('tt0110912', 'tt0251504') AND x = 'nm0634240'"
    searches = [("SELECT tconst, primarytitle FROM imdb.title_basics WHERE primarytitle = 'Pulp Fiction' LIMIT 3",
                 "[('tt0110912', 'Pulp Fiction')]")]
    assert unverified_ids(sql, searches) == ["nm0634240", "tt0251504"]
    assert unverified_ids("SELECT 1", []) == []


def test_guessed_id_does_not_count_even_if_it_shows_up():
    """Ο agent μαντεύει ένα ID, το ψάχνει με το ίδιο το ID και αυτό φαίνεται στο αποτέλεσμα: δεν αρκεί."""
    final = "SELECT averagerating FROM imdb.title_ratings WHERE tconst = 'tt0468569'"
    guessed = [("SELECT tconst, primarytitle FROM imdb.title_basics WHERE tconst = 'tt0468569'",
                "[('tt0468569', 'The Dark Knight')]")]
    assert unverified_ids(final, guessed) == ["tt0468569"]
    # IDs που φάνηκαν σε ερώτημα χωρίς φίλτρο τίτλου/ονόματος (π.χ. LIMIT 3) επίσης δεν μετράνε
    browse = [("SELECT * FROM imdb.title_basics WHERE titletype = 'movie' LIMIT 3", "[('tt0468569', 'movie')]")]
    assert unverified_ids(final, browse) == ["tt0468569"]
    found = [("SELECT tconst FROM imdb.title_basics WHERE lower(primarytitle) = lower('The Dark Knight')",
              "[('tt0468569',)]")]
    assert unverified_ids(final, found) == []


@pytest.mark.parametrize("sql", [
    "SELECT tconst FROM imdb.title_basics WHERE primarytitle = 'Inception'",
    "SELECT nconst FROM imdb.name_basics nb WHERE nb.primaryname ILIKE '%nolan%' LIMIT 5",
    "SELECT * FROM imdb.title_basics t WHERE LOWER(t.originaltitle) LIKE 'sen to%'",
    "SELECT nconst FROM imdb.name_basics WHERE primaryname IN ('Brad Pitt', 'George Clooney')",
    "SELECT titleid FROM imdb.title_akas WHERE title = 'Le fabuleux destin d''Amélie Poulain'",
])
def test_name_search_detected(sql):
    assert is_name_search(sql)


@pytest.mark.parametrize("sql", [
    "SELECT * FROM imdb.title_basics LIMIT 3",
    "SELECT * FROM imdb.title_basics WHERE titletype = 'movie' LIMIT 3",
    "SELECT primarytitle FROM imdb.title_basics WHERE tconst = 'tt0468569'",
    "SELECT * FROM imdb.name_basics WHERE nconst = 'nm0634240' ORDER BY primaryname",
    "SELECT * FROM imdb.title_basics WHERE primarytitle = 'tt0468569'",
])
def test_not_a_name_search(sql):
    assert not is_name_search(sql)


# ---------------- correctness ----------------
def test_values_from_different_rows_do_not_combine():
    gt = [("Inception", 2010)]
    gen = [("Inception", 1999), ("Memento", 2010)]
    assert compare_rows(gt, gen) == {"strict": False, "lenient": False}


def test_titles_with_commas_are_not_split():
    gt = [("The Good, the Bad and the Ugly",)]
    assert compare_rows(gt, [("the good, the bad and the ugly",)])["strict"]
    assert not compare_rows(gt, [("The Good",), ("the Bad and the Ugly",)])["lenient"]


def test_extra_columns_lenient_only():
    gt = [("Quentin Tarantino",)]
    gen = [("Quentin Tarantino", "nm0000233")]
    assert compare_rows(gt, gen) == {"strict": False, "lenient": True}


def test_single_number_not_matched_by_wide_row_strict():
    gt = [(5,)]
    gen = [("Some Movie", 5, 2001, 120)]
    assert compare_rows(gt, gen)["strict"] is False


def test_numbers_normalized_and_order_free():
    gt = [(Decimal("8.6333333"),), (3,)]
    gen = [(3.0,), (8.63,)]
    assert compare_rows(gt, gen)["strict"]
    assert compare_rows([("1994",)], [(1994,)])["strict"]


def test_row_count_must_match():
    assert not compare_rows([("a",)], [("a",), ("b",)])["lenient"]
    assert not compare_rows([("a",), ("a",)], [("a",)])["lenient"]


def test_duplicates_need_distinct_rows():
    assert compare_rows([("a",), ("a",)], [("a",), ("a",)])["strict"]
    assert not compare_rows([("a",), ("a",)], [("a",), ("b",)])["lenient"]


def test_judge_na_is_independent_of_agent_error():
    no_gt = {"ok": True, "rows": []}
    assert judge(no_gt, {"ok": False, "rows": []}) == {"strict": "NA", "lenient": "NA"}
    assert judge(None, {"ok": False, "rows": []}) == {"strict": "NA", "lenient": "NA"}
    assert judge({"ok": True, "rows": [(1,)]}, {"ok": False, "rows": []}) == {"strict": "No", "lenient": "No"}


# ---------------- cache guard ----------------
def _meta():
    with open(os.path.join(ROOT, "benchmark_meta.json"), encoding="utf-8") as f:
        return json.load(f)


def test_guard_professor_examples():
    assert cache_guard.compare("How many movies did Christopher Nolan direct before 2010?",
                               "How many movies did Christopher Nolan direct after 2010?")
    assert cache_guard.compare("What is the lowest rated movie directed by Quentin Tarantino?",
                               "What is the highest rated movie directed by Quentin Tarantino?")
    assert cache_guard.compare("Who wrote the movie Alien?", "Who directed the movie Alien?")
    assert cache_guard.compare("Which movies directed by Steven Spielberg have a rating below 7?",
                               "Which movies directed by Steven Spielberg have a rating above 7?")


def test_guard_compares_the_asked_field():
    """Q179: το "average runtime" δεν πρέπει να ξαναχρησιμοποιεί το SQL του "average rating"."""
    r = cache_guard.compare("What is the average runtime of movies directed by Christopher Nolan?",
                            "What is the average rating of movies directed by Christopher Nolan?")
    assert r and "attributes" in r[0]
    assert cache_guard.compare("How many votes does the movie Inception have?",
                               "What is the IMDb rating of the movie Inception?")
    assert cache_guard.compare("In what year was Stanley Kubrick born?", "In what year did Stanley Kubrick die?")
    assert cache_guard.compare("Which actors starred in the movie Heat (1995)?",
                               "Which actresses starred in the movie Heat (1995)?")
    # παραφράσεις με το ίδιο πεδίο περνούν
    assert cache_guard.compare("What is the runtime of the movie Titanic (1997)?",
                               "How long is the movie Titanic (1997)?") == []


def test_guard_entities_do_not_need_capitals():
    assert cache_guard.compare("who directed pulp fiction?", "who directed the dark knight?")
    assert cache_guard.compare("how many movies did christopher nolan direct?",
                               "how many movies did steven spielberg direct?")
    assert cache_guard.compare("what is the average rating of horror movies released in 2018?",
                               "what is the average rating of comedy movies released in 2018?")
    assert cache_guard.compare("who directed pulp fiction?", "Who directed the movie Pulp Fiction?") == []


def test_guard_on_calibration_pairs():
    with open(os.path.join(ROOT, "calibration_pairs.json"), encoding="utf-8") as f:
        cal = json.load(f)
    for p in cal:
        for q1, q2 in ((p["q1"], p["q2"]), (p["q1"].lower(), p["q2"].lower())):
            blocked = bool(cache_guard.compare(q2, q1))
            assert blocked == (p["label"] != "same"), (p, q1, q2)


def test_guard_on_benchmark_groups():
    meta = _meta()
    for k, v in meta.items():
        if "paraphrase_of" in v:  # B: πρέπει να επιτρέπεται η επαναχρησιμοποίηση
            assert cache_guard.compare(v["question"], meta[str(v["paraphrase_of"])]["question"]) == [], k
        if "same_template_as" in v:  # C: άλλη οντότητα -> μπλοκάρεται
            assert cache_guard.compare(v["question"], meta[str(v["same_template_as"])]["question"]), k
        if "opposite_of" in v:  # D: αντίθετη συνθήκη -> μπλοκάρεται
            assert cache_guard.compare(v["question"], meta[str(v["opposite_of"])]["question"]), k


# ---------------- benchmark ----------------
def test_benchmark_shape():
    meta = _meta()
    from collections import Counter
    assert Counter(v["group"] for v in meta.values()) == {"A": 30, "B": 30, "C": 50, "D": 30, "E": 60}
    with open(os.path.join(ROOT, "benchmark_questions.txt"), encoding="utf-8") as f:
        qs = [s.strip() for s in f if s.strip() and not s.startswith("#")]
    assert qs == [meta[str(i)]["question"] for i in range(1, 201)]
    with open(os.path.join(ROOT, "calibration_pairs.json"), encoding="utf-8") as f:
        cal = json.load(f)
    assert not ({p["q1"] for p in cal} | {p["q2"] for p in cal}) & set(qs)
    from collections import Counter as C
    assert C(p["label"] for p in cal) == {"same": 90, "different_entity": 90, "opposite": 40, "unrelated": 30}
    import sys
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import build_benchmark
    assert build_benchmark.check_calibration_disjoint(cal, qs) == []


# ---------------- tune_thresholds ----------------
def test_guarded_threshold_relies_on_guard_only_for_opposites():
    import tune_thresholds as tt
    labels = ["same", "same", "different_entity", "opposite", "unrelated"]
    scores = [0.80, 0.95, 0.72, 0.99, 0.40]
    guard_ok = [True, True, False, False, False]
    t, _ = tt.choose_exact_guarded(scores, labels, guard_ok)
    assert t == 0.80                      # πάνω από το 0.72 της άλλης οντότητας, και κανένα λάθος Exact
    assert tt.guarded_stats(scores, labels, guard_ok, t) == (1.0, 1.0, 0)
    t_reuse, why = tt.choose_exact(scores, labels)
    assert "ΠΡΟΣΟΧΗ" in why               # χωρίς έλεγχο δεν υπάρχει όριο με precision=1


def test_summarize_counts_wrong_cached_sql():
    import summarize
    base = {"Run": "1", "Question ID": "1", "Group": "A", "Similarity Score": "0", "Cached Question": "", "Guard": "",
            "T_total (s)": "1", "ReAct Steps": "1", "Hit Step Limit": "No", "Repeated-Query Stop": "No",
            "Ollama Timeout": "No", "Unverified IDs": "", "Status": "ok", "Final SQL": "SELECT 1",
            "Format Retries": "0", "Correct (lenient)": "No"}
    rows = [
        dict(base, **{"Match Type": "Zero-Shot", "Added To Cache": "Yes", "Correct (strict)": "No",
                      "Cached Entry Correct": ""}),
        dict(base, **{"Match Type": "Exact Match", "Added To Cache": "No", "Correct (strict)": "No",
                      "Cached Entry Correct": "No"}),
        dict(base, **{"Match Type": "Similar Match", "Added To Cache": "Yes", "Correct (strict)": "Yes",
                      "Cached Entry Correct": "No"}),
        dict(base, **{"Match Type": "Similar Match", "Added To Cache": "No", "Correct (strict)": "No",
                      "Cached Entry Correct": "Yes"}),
    ]
    s = summarize.run_stats(rows)
    assert (s["cache_added"], s["cache_added_wrong"]) == (2, 1)
    assert (s["served"], s["served_wrong"], s["served_wrong_reused"]) == (3, 2, 1)
    assert s["wrong_after_wrong"] == 1 and s["served_right_but_wrong"] == 1
    text = summarize.summarize({"nocache": {1: rows}, "cosine_verified": {1: rows},
                                "cosine_unverified": {1: rows}})
    header = next(l for l in text.splitlines() if l.startswith("| | nocache"))
    assert header == "| | nocache | cosine_verified | cosine_unverified |"
    assert "Λάθος SQL στη cache" in text


def test_summarize_compares_with_nocache_run():
    import summarize
    assert summarize.baseline_config("cosine_unverified") == "nocache"
    assert summarize.baseline_config("cosine_reuse_verified_llama3.1-8b") == "nocache_llama3.1-8b"
    assert summarize.baseline_config("nocache") is None and summarize.baseline_config("fixed_examples") is None

    def row(qid, ok, match="Similar Match", cached="No"):
        return {"Question ID": qid, "Correct (strict)": ok, "Match Type": match, "Cached Entry Correct": cached}
    nocache = [row(q, ok, "Zero-Shot", "") for q, ok in
               [("1", "Yes"), ("2", "Yes"), ("3", "Yes"), ("4", "No"), ("5", "Yes"), ("6", "Yes")]]
    rows = [row("1", "No", "Exact Match"),            # διαδόθηκε αυτούσιο
            row("2", "No"),                           # λάθος μετά από λάθος hint
            row("3", "No", "Exact→Similar (guard)"),  # και αυτό είναι hint
            row("4", "No"),                           # λάθος και χωρίς cache: δεν μετρά
            row("5", "No", cached="Yes"),             # η καταχώριση ήταν σωστή: δεν μετρά
            row("6", "Yes")]                          # σωστό παρά το λάθος hint
    assert summarize.cache_harm(rows, nocache) == {"harm": 3, "harm_exact": 1, "harm_hint": 2}
    assert summarize.cache_harm(rows, None) == {} == summarize.cache_harm(rows, nocache[:3])


# ---------------- νέα πειράματα: σταθερά παραδείγματα, άλλο μοντέλο, δεύτερη βάση ----------------
def test_config_names_do_not_collide():
    pytest.importorskip("ollama")
    pytest.importorskip("psycopg2")
    import evaluate
    name = lambda *a: evaluate.parse_args(list(a)).config  # noqa: E731
    assert name("--mode", "nocache") == "nocache"
    assert name("--mode", "nocache", "--model", "qwen2.5") == "nocache"
    assert name("--similarity", "cosine") == "cosine_verified"
    assert name("--mode", "nocache", "--model", "llama3.1:8b") == "nocache_llama3.1-8b"
    assert name("--similarity", "cosine", "--model", "llama3.1:8b") == "cosine_verified_llama3.1-8b"
    assert name("--mode", "fixed") == "fixed_examples"


def test_fixed_examples_are_not_in_the_benchmark():
    with open(os.path.join(ROOT, "fixed_examples.json"), encoding="utf-8") as f:
        examples = json.load(f)
    assert 3 <= len(examples) <= 5
    questions = " ".join(v["question"] for v in _meta().values())
    for e in examples:
        assert check_read_only_sql(e["sql"]) is None
        assert e["question"] not in questions
    for entity in ("Good Will Hunting", "The Big Lebowski", "Sandra Bullock", "Nora Ephron", "Romance", "1987"):
        assert any(entity in e["question"] for e in examples)
        assert entity not in questions


def test_superhero_fixed_examples_are_not_in_the_questions():
    d = os.path.join(ROOT, "bird_superhero")
    with open(os.path.join(d, "fixed_examples.json"), encoding="utf-8") as f:
        examples = json.load(f)
    with open(os.path.join(d, "questions.txt"), encoding="utf-8") as f:
        questions = f.read().lower()
    with open(os.path.join(d, "ground_truth.json"), encoding="utf-8") as f:
        gold = f.read().lower()
    assert len(examples) == 5
    for e in examples:
        assert check_read_only_sql(e["sql"]) is None and "(Evidence: " in e["question"]
    for entity in ("Hellboy", "Yellow", "George Lucas", "Android", "Combat", "Telepathy", "'Good'", "Alien"):
        assert any(entity in e["sql"] for e in examples)
        assert entity.lower() not in questions and entity.lower() not in gold
    import sys
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    from build_bird_superhero import TABLES
    assert all(any(f"public.{t} " in e["sql"] for e in examples) for t in TABLES)


def test_superhero_files():
    import sys
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    from build_bird_superhero import TABLES, convert_questions
    from collections import Counter
    d = os.path.join(ROOT, "bird_superhero")
    with open(os.path.join(d, "meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    with open(os.path.join(d, "ground_truth.json"), encoding="utf-8") as f:
        gold = json.load(f)
    with open(os.path.join(d, "questions.txt"), encoding="utf-8") as f:
        assert [s.strip() for s in f if s.strip() and not s.startswith("#")] == \
            [meta[str(i)]["question"] for i in range(1, 53)]
    assert set(gold) == set(meta)
    assert Counter(v["group"] for v in meta.values()) == {"simple": 14, "moderate": 26, "challenging": 12}
    assert all(check_read_only_sql(sql) is None for sql in gold.values())
    # Μόνο οι πίνακες της Superhero, κανένας από τις άλλες 10 βάσεις του BIRD
    with open(os.path.join(d, "superhero.sql"), encoding="utf-8") as f:
        assert {line.split("public.")[1].split()[0] for line in f if line.startswith("CREATE TABLE")} == TABLES
    q, g, m = convert_questions([
        {"db_id": "other", "question": "x", "evidence": "", "SQL": "SELECT 1", "difficulty": "simple", "question_id": 1},
        {"db_id": "superhero", "question": "Who?", "evidence": "a\nb", "SQL": "SELECT 2", "difficulty": "simple",
         "question_id": 7}])
    assert (q, g, m["1"]["bird_question_id"]) == (["Who? (Evidence: a b)"], {"1": "SELECT 2"}, 7)


def test_guard_allows_no_reuse_between_superhero_questions():
    """Οι 52 ερωτήσεις είναι όλες διαφορετικές: ο έλεγχος δεν πρέπει να επιτρέψει κανένα Exact."""
    with open(os.path.join(ROOT, "bird_superhero", "meta.json"), encoding="utf-8") as f:
        qs = [v["question"] for v in json.load(f).values()]
    assert [(a, b) for a in qs for b in qs if a != b and not cache_guard.compare(a, b)] == []


def test_summary_without_cache_configs():
    """Η ρύθμιση με σταθερά παραδείγματα μπαίνει δίπλα στο nocache και όχι στον πίνακα διάδοσης λαθών."""
    import summarize
    runs = summarize.load_runs(os.path.join(ROOT, "results"))
    text = summarize.summarize({"cosine_verified": runs["cosine_verified"], "fixed_examples": runs["nocache"],
                                "nocache": runs["nocache"], "nocache_llama3.1-8b": runs["nocache"]})
    assert "| | nocache | fixed_examples | cosine_verified | nocache_llama3.1-8b |" in text
    assert "| | cosine_verified |\n" in text
