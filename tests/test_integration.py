"""Tests με πραγματική PostgreSQL (συνθετική μικρή βάση) και ψεύτικο LLM.

Τρέχουν μόνο αν οριστεί η TEST_PGDATABASE (μια ΔΟΚΙΜΑΣΤΙΚΗ βάση: το test τη γεμίζει με το
tests/fixtures/mini_imdb.sql και δημιουργεί τον ρόλο imdb_reader). Παράδειγμα:
    createdb imdb_test
    TEST_PGDATABASE=imdb_test PGUSER=postgres python -m pytest -q tests/test_integration.py
"""
import json
import os
import shutil
import subprocess

import pytest

psycopg2 = pytest.importorskip("psycopg2")
pytest.importorskip("ollama")

DB = os.environ.get("TEST_PGDATABASE")
pytestmark = pytest.mark.skipif(not DB, reason="TEST_PGDATABASE δεν ορίστηκε")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADMIN_USER = os.environ.get("PGUSER", "postgres")
ADMIN_PW = os.environ.get("PGPASSWORD")


def _admin_conn():
    c = psycopg2.connect(dbname=DB, user=ADMIN_USER, password=ADMIN_PW,
                         host=os.environ.get("PGHOST", "localhost"), port=os.environ.get("PGPORT", "5432"))
    c.autocommit = True
    return c


@pytest.fixture(scope="module")
def ev():
    admin = _admin_conn()
    with admin.cursor() as cur, open(os.path.join(ROOT, "tests", "fixtures", "mini_imdb.sql"), encoding="utf-8") as f:
        cur.execute(f.read())
        cur.execute("DROP OWNED BY imdb_reader" if _role_exists(cur) else "SELECT 1")
        cur.execute("DROP ROLE IF EXISTS imdb_reader")
        sql = open(os.path.join(ROOT, "sql", "create_readonly_role.sql"), encoding="utf-8").read()
        sql = sql.replace(":pw", "'test'").replace("DATABASE imdb", f"DATABASE {DB}")
        cur.execute(sql)
    import evaluate
    evaluate._conn = None
    return evaluate


def _role_exists(cur):
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'imdb_reader'")
    return cur.fetchone() is not None


def _use_role(monkeypatch, ev, user, password):
    monkeypatch.setenv("PGDATABASE", DB)
    monkeypatch.setenv("PGUSER", user)
    if password is None:
        monkeypatch.delenv("PGPASSWORD", raising=False)
    else:
        monkeypatch.setenv("PGPASSWORD", password)
    if ev._conn is not None:
        ev._conn.close()
    ev._conn = None


def test_all_ground_truth_runs(ev, monkeypatch):
    _use_role(monkeypatch, ev, "imdb_reader", "test")
    with open(os.path.join(ROOT, "ground_truth.json"), encoding="utf-8") as f:
        gt = json.load(f)
    for k, sql in gt.items():
        res = ev.execute_sql(sql, 1000)
        assert res["ok"], (k, res["error"])


def test_role_check(ev, monkeypatch):
    _use_role(monkeypatch, ev, "imdb_reader", "test")
    assert ev.verify_read_only_role() == []
    _use_role(monkeypatch, ev, ADMIN_USER, ADMIN_PW)
    assert ev.verify_read_only_role()  # superuser -> προβλήματα


def test_set_config_cannot_unlock_writes(ev, monkeypatch):
    """Ακόμα και ως superuser (χωρίς τον ρόλο), το BEGIN READ ONLY κλείνει το κενό του set_config."""
    _use_role(monkeypatch, ev, ADMIN_USER, ADMIN_PW)
    conn = ev._get_conn()
    with conn.cursor() as cur:  # παρακάμπτουμε τον έλεγχο κειμένου, για να δοκιμάσουμε τη συναλλαγή
        cur.execute("BEGIN READ ONLY")
        with pytest.raises(psycopg2.Error):
            cur.execute("WITH s AS (SELECT set_config('transaction_read_only', 'off', true)) "
                        "SELECT * FROM s")
        cur.execute("ROLLBACK")
    res = ev.execute_sql("WITH x AS (DELETE FROM imdb.title_ratings RETURNING *) SELECT count(*) FROM x", 10)
    assert not res["ok"]
    assert ev.execute_sql("SELECT count(*) FROM imdb.title_ratings", 10)["rows"][0][0] == 9


# ---------------- ψεύτικο LLM ----------------
class FakeOllama:
    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def chat(self, model, messages, options, tools=None):
        self.calls += 1
        step = self.script.pop(0) if self.script else {"content": "```sql\nSELECT 1\n```"}
        if isinstance(step, Exception):
            raise step
        return {"message": {"role": "assistant", "content": step.get("content", ""),
                            "tool_calls": step.get("tool_calls")}}


def tool(sql):
    return {"tool_calls": [{"function": {"name": "query_database", "arguments": {"sql_query": sql}}}]}


def answer(sql):
    return {"content": f"```sql\n{sql}\n```"}


def test_agent_rejects_unseen_ids(ev, monkeypatch):
    _use_role(monkeypatch, ev, "imdb_reader", "test")
    good = "SELECT n.primaryname FROM imdb.title_directors d JOIN imdb.name_basics n ON n.nconst = d.nconst " \
           "WHERE d.tconst = 'tt0000001'"
    fake = FakeOllama([
        answer("SELECT * FROM imdb.title_directors WHERE tconst = 'tt0110912'"),        # ID από μνήμης
        tool("SELECT tconst FROM imdb.title_basics WHERE primarytitle = 'Pulp Fiction' LIMIT 3"),
        answer(good),
    ])
    monkeypatch.setattr(ev, "_ollama", fake)
    out = ev.generate_sql_agent("Who directed the movie Pulp Fiction?")
    assert out["id_rejections"] == 1 and out["finished"] and out["unverified_ids"] == []
    assert out["sql"] == good


def test_agent_rejects_guessed_id_that_was_queried_by_id(ev, monkeypatch):
    """Ο agent μαντεύει ID και το «επιβεβαιώνει» με WHERE tconst = ...: δεν αρκεί, απορρίπτεται."""
    _use_role(monkeypatch, ev, "imdb_reader", "test")
    guessed = "SELECT n.primaryname FROM imdb.title_directors d JOIN imdb.name_basics n ON n.nconst = d.nconst " \
              "WHERE d.tconst = 'tt0000001'"
    fake = FakeOllama([
        tool("SELECT primarytitle FROM imdb.title_basics WHERE tconst = 'tt0000001'"),   # ID από μνήμης
        answer(guessed),
        tool("SELECT tconst FROM imdb.title_basics WHERE primarytitle ILIKE 'pulp fiction' LIMIT 3"),
        answer(guessed),
    ])
    monkeypatch.setattr(ev, "_ollama", fake)
    out = ev.generate_sql_agent("Who directed the movie Pulp Fiction?")
    assert out["id_rejections"] == 1 and out["finished"] and out["unverified_ids"] == []


def test_stop_reasons_are_separate(ev, monkeypatch):
    _use_role(monkeypatch, ev, "imdb_reader", "test")
    q = "SELECT 1"
    monkeypatch.setattr(ev, "_ollama", FakeOllama([tool(q), tool(q), tool(q), answer(q)]))
    out = ev.generate_sql_agent("x")
    assert (out["repeated_stop"], out["hit_step_limit"], out["timeout"]) == (True, False, False)

    monkeypatch.setattr(ev, "_ollama", FakeOllama([TimeoutError("timed out"), answer(q)]))
    out = ev.generate_sql_agent("x")
    assert (out["repeated_stop"], out["hit_step_limit"], out["timeout"]) == (False, False, True)

    monkeypatch.setattr(ev, "_ollama", FakeOllama([tool(f"SELECT {i}") for i in range(20)]))
    out = ev.generate_sql_agent("x")
    assert (out["repeated_stop"], out["hit_step_limit"], out["timeout"]) == (False, True, False)


class DictCache:
    """Cache χωρίς μοντέλο: score από ένα λεξικό, για να ελέγξουμε την πολιτική Exact."""

    def __init__(self, score):
        self.items, self.score = [], score

    def lookup(self, q):
        it = self.items[-1] if self.items else {}
        return {"score": self.score if it else 0.0, "sql": it.get("sql"), "question": it.get("question"),
                "correct": it.get("correct", ""), "q_emb": None, "t_embed": 0.0, "t_search": 0.0}

    def add(self, q, sql, q_emb=None, correct=""):
        self.items.append({"question": q, "sql": sql, "correct": correct})


def test_guarded_exact_blocks_opposite(ev, monkeypatch):
    _use_role(monkeypatch, ev, "imdb_reader", "test")
    gt = json.load(open(os.path.join(ROOT, "ground_truth.json"), encoding="utf-8"))
    cfg = ev.parse_args(["--exact-threshold", "0.92", "--similar-threshold", "0.6"])
    cache = DictCache(score=0.99)
    after_sql = gt["111"]
    cache.add("How many movies did Christopher Nolan direct after 2010?", after_sql)
    # Ο ψεύτικος agent απαντά σωστά για το "before"
    monkeypatch.setattr(ev, "_ollama", FakeOllama([answer(gt["112"])]))
    row = ev.process_question(112, "How many movies did Christopher Nolan direct before 2010?", cache, gt, cfg)
    assert row["Match Type"] == "Exact→Similar (guard)"
    assert row["Correct (strict)"] == "Yes"
    # Παράφραση: επαναχρησιμοποίηση χωρίς LLM
    cache2 = DictCache(score=0.99)
    cache2.add("Who directed the movie Pulp Fiction?", gt["1"])
    monkeypatch.setattr(ev, "_ollama", FakeOllama([]))
    row = ev.process_question(31, "Can you tell me the name of the director of Pulp Fiction?", cache2, gt, cfg)
    assert row["Match Type"] == "Exact Match" and row["T_llm (s)"] == 0.0 and row["Correct (strict)"] == "Yes"


@pytest.mark.parametrize("policy,expect_added", [("verified", "No"), ("unverified", "Yes")])
def test_cache_policy_keeps_wrong_sql_out(ev, monkeypatch, policy, expect_added):
    """verified: SQL που τρέχει αλλά δίνει λάθος απάντηση δεν μπαίνει στη cache· unverified: μπαίνει."""
    _use_role(monkeypatch, ev, "imdb_reader", "test")
    gt = json.load(open(os.path.join(ROOT, "ground_truth.json"), encoding="utf-8"))
    cfg = ev.parse_args(["--exact-threshold", "0.92", "--similar-threshold", "0.6", "--cache-policy", policy])
    assert cfg.config == f"cosine_{policy}"
    cache = DictCache(score=0.0)
    wrong = "SELECT n.primaryname FROM imdb.name_basics n WHERE n.primaryname = 'Christopher Nolan'"
    monkeypatch.setattr(ev, "_ollama", FakeOllama([answer(wrong)]))
    row = ev.process_question(1, "Who directed the movie Pulp Fiction?", cache, gt, cfg)
    assert row["Status"] == "ok" and row["Correct (strict)"] == "No"
    assert row["Added To Cache"] == expect_added
    # Σωστό SQL μπαίνει και με τις δύο πολιτικές, με σημείωση ότι είναι σωστό
    monkeypatch.setattr(ev, "_ollama", FakeOllama([answer(gt["1"])]))
    row = ev.process_question(1, "Who directed the movie Pulp Fiction?", cache, gt, cfg)
    assert row["Added To Cache"] == "Yes" and cache.items[-1]["correct"] == "Yes"


def test_answer_in_words_gets_one_retry(ev, monkeypatch):
    _use_role(monkeypatch, ev, "imdb_reader", "test")
    q = "SELECT n.primaryname FROM imdb.name_basics n WHERE n.primaryname = 'Quentin Tarantino'"
    fake = FakeOllama([tool(q), {"content": "The director of Pulp Fiction is Quentin Tarantino."}, answer(q)])
    monkeypatch.setattr(ev, "_ollama", fake)
    out = ev.generate_sql_agent("Who directed the movie Pulp Fiction?")
    assert out["format_retries"] == 1 and out["finished"] and out["sql"] == q


def test_fixed_examples_reach_the_llm_and_nocache_is_unchanged(ev, monkeypatch):
    _use_role(monkeypatch, ev, "imdb_reader", "test")
    monkeypatch.chdir(ROOT)
    gt = json.load(open(os.path.join(ROOT, "ground_truth.json"), encoding="utf-8"))
    question = "Who directed the movie Pulp Fiction?"
    seen = []

    class Recorder(FakeOllama):
        def chat(self, model, messages, options, tools=None):
            seen.append(messages[1]["content"])
            return super().chat(model, messages, options, tools)

    for mode, match_type in (("nocache", "No-Cache"), ("fixed", "Fixed Examples")):
        monkeypatch.setattr(ev, "_ollama", Recorder([answer(gt["1"])]))
        row = ev.process_question(1, question, None, gt, ev.parse_args(["--mode", mode]))
        assert row["Match Type"] == match_type and row["Correct (strict)"] == "Yes"
        assert row["Added To Cache"] == "No"
    assert seen[0] == question
    examples = json.load(open(os.path.join(ROOT, "fixed_examples.json"), encoding="utf-8"))
    assert question in seen[1] and all(e["sql"] in seen[1] for e in examples)
    for e in examples:
        assert ev.execute_sql(e["sql"], 10)["ok"]


def test_superhero_loads_and_all_ground_truth_runs(ev, monkeypatch):
    """Χρειάζεται psql, γιατί το αρχείο έχει δεδομένα σε μορφή COPY."""
    if not shutil.which("psql"):
        pytest.skip("δεν βρέθηκε το psql")
    with _admin_conn().cursor() as cur:
        cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    subprocess.run(["psql", "-q", "-X", "-U", ADMIN_USER, "-h", os.environ.get("PGHOST", "localhost"), "-d", DB,
                    "-f", os.path.join(ROOT, "bird_superhero", "superhero.sql")], check=True)
    _use_role(monkeypatch, ev, "imdb_reader", "test")
    assert ev.verify_read_only_role() == []
    with open(os.path.join(ROOT, "bird_superhero", "ground_truth.json"), encoding="utf-8") as f:
        for k, q in json.load(f).items():
            res = ev.execute_sql(q, 1000)
            assert res["ok"] and res["rows"], (k, res)
