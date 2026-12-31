"""Autonomous SQL agent με semantic cache: ένα script για όλες τις ρυθμίσεις του πειράματος.

Παραδείγματα:
    python evaluate.py --mode nocache --runs 3              # χωρίς cache (σημείο αναφοράς)
    python evaluate.py --mode fixed --runs 3                # χωρίς cache, ίδια σταθερά παραδείγματα σε κάθε ερώτηση
    python evaluate.py --mode nocache --model llama3.1:8b   # άλλο LLM (αρχεία nocache_llama3.1-8b_run*.csv)
    python evaluate.py --similarity cosine --runs 3         # cache με cosine (all-MiniLM-L6-v2)
    python evaluate.py --similarity bertscore --runs 3      # cache με BERTScore (roberta-large)
    python summarize.py                                     # μέσος όρος και διασπορά ανά ρύθμιση

Κάθε run ξεκινά με άδεια cache (cold start) και γράφει:
    results/<config>_run<k>.csv        μία γραμμή ανά ερώτηση
    results/<config>_run<k>.meta.json  ρυθμίσεις, εκδόσεις πακέτων, digest του μοντέλου Ollama
    results/cache/<config>_run<k>.json η cache στο τέλος του run
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import importlib.metadata
import json
import os
import platform
import re
import sys
import time

import ollama
import psycopg2

import cache_guard
from correctness import judge
from sql_utils import check_read_only_sql, extract_sql, strip_trailing_semicolons, unverified_ids

# =========================================================
# 1. ΡΥΘΜΙΣΕΙΣ
# =========================================================
# Τα όρια διαβάζονται από το thresholds_<similarity>.json (tune_thresholds.py).
# Οι τιμές εδώ χρησιμοποιούνται μόνο αν δοθούν ρητά με --exact-threshold / --similar-threshold.
EXACT_MATCH_LIMIT = 0.92
SIMILAR_MATCH_LIMIT = 0.60

MODEL_NAME = "qwen2.5:latest"
EMBEDDING_MODEL_NAME = "all-MiniLM-L6-v2"
BERT_LANG = "en"                   # bert_score: lang="en" -> roberta-large
BERT_RESCALE_WITH_BASELINE = True  # τιμές F1 σε κλίμακα ~0-1

QUESTIONS_FILE = "benchmark_questions.txt"
GROUND_TRUTH_FILE = "ground_truth.json"
META_FILE = "benchmark_meta.json"
EXAMPLES_FILE = "fixed_examples.json"   # μόνο για --mode fixed
RESULTS_DIR = "results"

MAX_AGENT_STEPS = 15
MAX_REPEATED_QUERIES = 2      # ίδιο ερώτημα ξανά και ξανά -> διακοπή του βρόχου
MAX_ID_REJECTIONS = 2         # πόσες φορές απορρίπτουμε τελικό SQL με IDs που δεν βρέθηκαν με αναζήτηση τίτλου/ονόματος
MAX_FORMAT_RETRIES = 1        # τελική απάντηση χωρίς SQL (π.χ. "The director is ...") -> ζητάμε ξανά το SQL
NUM_PREDICT = 1024            # όριο tokens ανά απάντηση
OLLAMA_TIMEOUT_S = 180        # timeout ανά κλήση στο Ollama
TOOL_MAX_ROWS = 50            # γραμμές που βλέπει το LLM στην εξερεύνηση
FINAL_MAX_ROWS = 1000         # γραμμές του τελικού αποτελέσματος
TOOL_RESULT_MAX_CHARS = 3000  # όριο μεγέθους tool output προς το LLM
STATEMENT_TIMEOUT_MS = 30000
CACHE_EMPTY_RESULTS = False   # True: αποθήκευση και SQL που επέστρεψε 0 γραμμές

# Στήλες του CSV
CSV_COLUMNS = [
    "Run", "Question ID", "Group", "Question", "Match Type", "Similarity Score", "Cached Question", "Guard",
    "Cache Size", "T_embed (s)", "T_search (s)", "T_cache (s)", "T_llm (s)", "T_db (s)", "T_total (s)",
    "ReAct Steps", "Hit Step Limit", "Repeated-Query Stop", "Ollama Timeout", "ID Rejections", "Format Retries", "Unverified IDs",
    "Added To Cache", "Cached Entry Correct", "Rows", "Status", "Correct (strict)", "Correct (lenient)",
    "Peak Context Tokens", "Output Tokens", "Conversation Chars", "Final SQL",
]

_ollama: ollama.Client | None = None

# =========================================================
# 2. SYSTEM PROMPT
# =========================================================
SYSTEM_PROMPT = """
You are an Autonomous PostgreSQL Database Agent. You know NOTHING about the database schema.
You MUST discover everything dynamically using the 'query_database' tool. Do NOT guess table or column names.
Do not rely on pre-trained knowledge about any dataset.

STEPS TO FOLLOW IN ORDER:
1. Run: SELECT table_schema, table_name FROM information_schema.tables WHERE table_schema NOT IN ('information_schema', 'pg_catalog');
2. Query information_schema.columns to find the exact column names and types of the relevant tables.
3. Run SELECT * FROM <schema.table> LIMIT 3 to see the exact data format. For columns that seem to hold a category or type, check their distinct values (SELECT DISTINCT <column> FROM <schema.table> LIMIT 20) before filtering on them.
4. Search the database for the exact identifiers of any names or titles mentioned in the question. If several rows match a name, choose the one with the most associated ratings/votes data.
5. STOP using the tool and write the final SQL.

RULES:
- Always use fully qualified names (schema.table) exactly as returned by information_schema.
- Always use LIMIT in exploration queries. Tables can be very large: avoid COUNT(*) or SELECT * without a filter or LIMIT.
- JOIN the necessary tables so the final output shows human-readable text, not raw identifiers.
- NEVER guess identifiers or key values from pre-trained knowledge. ALWAYS look them up with the tool first.
- Your final answer must be ONLY the SQL query inside a ```sql ``` block, with no other text.
"""

NO_SQL_MSG = (
    "Your answer did not contain a SQL query. Do not answer in words. Output ONLY the final SQL query that "
    "answers the question, inside a ```sql block. You may reuse a query you already ran if it answers the question."
)

ID_REJECTION_MSG = (
    "Your SQL uses these identifiers, which you did not find by searching for a title or a name in this "
    "conversation: {ids}. An identifier is accepted only if it appeared in the result of a query_database call "
    "that filters by the title or name text (not by the identifier itself). Do NOT write identifiers from memory. "
    "Look them up by title or name, or filter by the title/name in the final SQL instead, then output ONLY the "
    "final SQL in a ```sql block."
)

# =========================================================
# 3. ΒΑΣΗ ΔΕΔΟΜΕΝΩΝ (read-only) & ΕΡΓΑΛΕΙΟ ΤΟΥ AGENT
# =========================================================
# Τρία επίπεδα προστασίας:
#  (α) έλεγχος του κειμένου (sql_utils.check_read_only_sql): μόνο ένα SELECT/WITH, χωρίς
#      εντολές αλλαγής δεδομένων ή επικίνδυνες συναρτήσεις όπως set_config,
#  (β) κάθε ερώτημα τρέχει σε δική του συναλλαγή BEGIN READ ONLY ... ROLLBACK, άρα ακόμα κι
#      αν κάτι περάσει τον έλεγχο, δεν μπορεί να γράψει, και καμία ρύθμιση δεν μένει στη σύνδεση,
#  (γ) σύνδεση με ρόλο που έχει ΜΟΝΟ δικαίωμα SELECT στο imdb (sql/create_readonly_role.sql).
#      Ελέγχεται στην αρχή από τη verify_read_only_role().
_conn = None


def _get_conn():
    global _conn
    if _conn is None or _conn.closed:
        _conn = psycopg2.connect(
            dbname=os.environ.get("PGDATABASE", "imdb"),
            user=os.environ["PGUSER"],
            password=os.environ.get("PGPASSWORD"),
            host=os.environ.get("PGHOST", "localhost"),
            port=os.environ.get("PGPORT", "5432"),
            options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c default_transaction_read_only=on",
        )
        _conn.autocommit = True  # οι συναλλαγές ανοίγουν ρητά με BEGIN READ ONLY
    return _conn


def execute_sql(sql: str, max_rows: int) -> dict:
    """Εκτελεί ΜΟΝΟ ένα SELECT/WITH μέσα σε read-only συναλλαγή. Επιστρέφει {'ok', 'rows', 'error'}."""
    sql = strip_trailing_semicolons(sql)
    problem = check_read_only_sql(sql)
    if problem:
        return {"ok": False, "rows": [], "error": problem}
    conn = _get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("BEGIN READ ONLY")
            try:
                cur.execute(sql)
                rows = cur.fetchmany(max_rows)
            finally:
                cur.execute("ROLLBACK")
        return {"ok": True, "rows": rows, "error": None}
    except Exception as e:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001  η σύνδεση χάθηκε: θα ανοίξει νέα στην επόμενη κλήση
            conn.close()
        return {"ok": False, "rows": [], "error": str(e).strip()}


def verify_read_only_role() -> list[str]:
    """Επιστρέφει λίστα προβλημάτων αν ο τρέχων ρόλος μπορεί να γράψει (κενή = εντάξει)."""
    problems = []
    with _get_conn().cursor() as cur:
        cur.execute("SELECT current_user, rolsuper, rolcreaterole, rolcreatedb FROM pg_roles "
                    "WHERE rolname = current_user")
        user, sup, createrole, createdb = cur.fetchone()
        if sup:
            problems.append(f"ο ρόλος '{user}' είναι superuser")
        if createrole or createdb:
            problems.append(f"ο ρόλος '{user}' μπορεί να δημιουργεί ρόλους ή βάσεις")
        cur.execute("SELECT table_schema || '.' || table_name FROM information_schema.tables "
                    "WHERE table_schema NOT IN ('pg_catalog', 'information_schema') AND has_table_privilege("
                    "quote_ident(table_schema) || '.' || quote_ident(table_name), "
                    "'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')")
        writable = [r[0] for r in cur.fetchall()]
        if writable:
            problems.append(f"ο ρόλος '{user}' μπορεί να γράψει σε {len(writable)} πίνακες (π.χ. {writable[:3]})")
        cur.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' "
                    "AND nspname <> 'information_schema' AND has_schema_privilege(nspname, 'CREATE')")
        creatable = [r[0] for r in cur.fetchall()]
        if creatable:
            problems.append(f"ο ρόλος '{user}' μπορεί να δημιουργεί αντικείμενα στα schemas {creatable}")
    return problems


def query_database(sql_query: str) -> str:
    """Execute a read-only SQL SELECT query against the PostgreSQL IMDb database.

    Args:
        sql_query: The SQL SELECT query to run.

    Returns:
        The first rows of the result as text, or an error message starting with 'Database Error'.
    """
    res = execute_sql(sql_query, TOOL_MAX_ROWS)
    if not res["ok"]:
        return f"Database Error: {res['error']}"
    return str(res["rows"])[:TOOL_RESULT_MAX_CHARS]


# =========================================================
# 4. AGENT (ReAct)
# =========================================================
def _chat(messages, options, tools=None):
    kwargs = {"model": MODEL_NAME, "messages": messages, "options": options}
    if tools:
        kwargs["tools"] = tools
    return _ollama.chat(**kwargs)


def _count_tokens(usage: dict, response) -> None:
    """Κρατά πόσα tokens μέτρησε το Ollama. Μόνο καταγραφή: δεν επηρεάζει τον agent."""
    prompt, output = response.get("prompt_eval_count") or 0, response.get("eval_count") or 0
    usage["peak"] = max(usage["peak"], prompt + output)
    usage["output"] += output


def _conversation_chars(messages) -> int:
    """Χαρακτήρες όλης της συζήτησης. Αντίθετα με τα tokens, δεν επηρεάζεται αν το Ollama έκοψε την αρχή της."""
    return sum(len(m.get("content") or "") + sum(len(str(tc["function"]["arguments"]))
                                                 for tc in m.get("tool_calls") or []) for m in messages)


def examples_prompt(user_question: str, examples: list[dict]) -> str:
    """Ερώτηση + σταθερά παραδείγματα (--mode fixed). Οι οδηγίες είναι ίδιες με του hint της cache,
    ώστε η διαφορά από την cache να είναι ποια παραδείγματα δίνονται και όχι πώς δίνονται."""
    shown = "\n\n".join(f"Example question: {e['question']}\n```sql\n{e['sql']}\n```" for e in examples)
    return (
        f"Question: {user_question}\n\n"
        f"[EXAMPLES: These are other questions about the same database, each with its correct SQL:\n{shown}\n"
        f"The table and column names in these examples are real and exist in this database: reuse those exact names "
        f"instead of inventing new ones, and verify only what you still need. The examples are about different "
        f"titles, persons, numbers or conditions: check that every filter matches THIS question, and look up any "
        f"identifier instead of guessing it. "
        f"You can use them as templates, but output ONLY your final SQL in ```sql ``` blocks.]"
    )


def generate_sql_agent(user_question: str, hint_sql: str | None = None, seed: int | None = None,
                       examples: list[dict] | None = None) -> dict:
    """Τρέχει τον agent. Επιστρέφει sql, steps, τους λόγους διακοπής και τα IDs που δεν επαληθεύτηκαν."""
    if hint_sql:
        prompt_content = (
            f"Question: {user_question}\n\n"
            f"[HINT: A similar question was previously answered with this SQL:\n```sql\n{hint_sql}\n```\n"
            f"The table and column names in this hint are real and exist in this database: reuse those exact names "
            f"instead of inventing new ones, and verify only what you still need. The hint may be about a different "
            f"title, person, number or condition: check that every filter matches THIS question, and look up any "
            f"identifier again instead of copying it. "
            f"You can use it as a template, but output ONLY your final SQL in ```sql ``` blocks.]"
        )
    elif examples:
        prompt_content = examples_prompt(user_question, examples)
    else:
        prompt_content = user_question

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt_content},
    ]
    options = {"temperature": 0.0, "num_predict": NUM_PREDICT}
    if seed is not None:
        options["seed"] = seed

    final_text = ""
    finished = False
    timeout = repeated_stop = False
    steps = 0
    seen: dict = {}
    searches = []           # (SQL, αποτέλεσμα) κάθε κλήσης: ένα ID δεκτό μόνο αν βρέθηκε με αναζήτηση τίτλου/ονόματος
    repeats = 0
    id_rejections = 0
    format_retries = 0
    usage = {"peak": 0, "output": 0}

    for _ in range(MAX_AGENT_STEPS):
        steps += 1
        try:
            response = _chat(messages, options, tools=[query_database])
        except Exception as e:  # noqa: BLE001  (timeout, Ollama κατέβηκε κ.λπ.)
            print(f"   ⚠️ [OLLAMA ΣΦΑΛΜΑ/TIMEOUT]: {e}")
            timeout = True
            break
        _count_tokens(usage, response)
        msg = response["message"]
        messages.append(msg)

        tool_calls = msg.get("tool_calls")
        if not tool_calls:
            final_text = msg.get("content") or ""
            if not extract_sql(final_text) and format_retries < MAX_FORMAT_RETRIES:
                format_retries += 1
                print(f"   ⚠️ [ΑΠΑΝΤΗΣΗ ΧΩΡΙΣ SQL]: {final_text[:150]!r}")
                messages.append({"role": "user", "content": NO_SQL_MSG})
                continue
            bad_ids = unverified_ids(extract_sql(final_text), searches)
            if bad_ids and id_rejections < MAX_ID_REJECTIONS:
                id_rejections += 1
                print(f"   ⚠️ [ID ΧΩΡΙΣ ΕΠΑΛΗΘΕΥΣΗ {id_rejections}]: {bad_ids}")
                messages.append({"role": "user", "content": ID_REJECTION_MSG.format(ids=", ".join(bad_ids))})
                continue
            finished = True
            break

        for tc in tool_calls:
            name = tc["function"]["name"]
            args = tc["function"]["arguments"] or {}
            if name == "query_database" and "sql_query" in args:
                key = " ".join(str(args["sql_query"]).split()).lower()
                if key in seen:
                    repeats += 1
                    print(f"   ⚠️ [ΕΠΑΝΑΛΗΨΗ {repeats}]: {args['sql_query']}")
                    result = (f"Database Error: you already ran this exact query and it returned: {seen[key][:300]} "
                              f"Do NOT repeat it. Use only table and column names that appeared in the schema "
                              f"results above, or write your final answer.")
                else:
                    print(f"   🔍 [ΕΞΕΡΕΥΝΗΣΗ]: {args['sql_query']}")
                    result = query_database(args["sql_query"])
                    seen[key] = result
                    searches.append((str(args["sql_query"]), result))
            else:
                result = f"Database Error: unknown tool or missing 'sql_query' argument ({name})."
            messages.append({"role": "tool", "content": result, "name": name})

        if repeats >= MAX_REPEATED_QUERIES:
            print("   ⚠️ [ΔΙΑΚΟΠΗ]: ο agent επαναλαμβάνει το ίδιο ερώτημα. Ζητείται τελική απάντηση.")
            repeated_stop = True
            break

    hit_step_limit = not (finished or timeout or repeated_stop)
    if not finished:
        # Όριο βημάτων / βρόχος / timeout: ζητάμε τελική απάντηση χωρίς tools
        messages.append({
            "role": "user",
            "content": "Stop exploring. Based on what you found, output ONLY the final SQL query in a ```sql block.",
        })
        try:
            response = _chat(messages, options)
            _count_tokens(usage, response)
            final_text = response["message"].get("content") or ""
            if not extract_sql(final_text) and format_retries < MAX_FORMAT_RETRIES:
                format_retries += 1
                messages.append({"role": "assistant", "content": final_text})
                messages.append({"role": "user", "content": NO_SQL_MSG})
                response = _chat(messages, options)
                _count_tokens(usage, response)
                final_text = response["message"].get("content") or ""
        except Exception as e:  # noqa: BLE001
            print(f"   ⚠️ [OLLAMA ΣΦΑΛΜΑ/TIMEOUT στο τελικό κάλεσμα]: {e}")
            timeout = True
            final_text = final_text or ""

    sql = extract_sql(final_text)
    return {
        "sql": sql,
        "steps": steps,
        "finished": finished,
        "hit_step_limit": hit_step_limit,
        "repeated_stop": repeated_stop,
        "timeout": timeout,
        "id_rejections": id_rejections,
        "format_retries": format_retries,
        "unverified_ids": unverified_ids(sql, searches),
        "peak_context_tokens": usage["peak"] or "",
        "output_tokens": usage["output"] or "",
        "conversation_chars": _conversation_chars(messages),
        "raw": final_text,
    }


# =========================================================
# 5. SEMANTIC CACHE: cosine (embeddings) ή BERTScore
# =========================================================
class _CacheBase:
    def __init__(self, path: str):
        self.path = path
        self.items: list[dict] = []

    def clear(self):
        self.items = []
        if os.path.exists(self.path):
            os.remove(self.path)

    def _save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.items, f, indent=4, ensure_ascii=False)

    def _load_items(self):
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                self.items = json.load(f)


class CosineCache(_CacheBase):
    """Cosine similarity σε embeddings (προ-υπολογισμένα για την cache)."""

    def __init__(self, path: str, model_name: str, revision: str | None = None):
        super().__init__(path)
        import torch  # βαριές βιβλιοθήκες: φορτώνονται μόνο όταν χρειάζονται
        from sentence_transformers import SentenceTransformer, util
        self._torch, self._util = torch, util
        self.model = SentenceTransformer(model_name, revision=revision)
        self.model.encode("warm-up")  # να μη μετρηθεί η πρώτη (αργή) κλήση στο T_cache
        self.embs = None
        self._load_items()
        if self.items:
            self.embs = self._encode([it["question"] for it in self.items])

    def describe(self) -> dict:
        return {"similarity": "cosine", "embedding_model": EMBEDDING_MODEL_NAME}

    def _encode(self, texts):
        return self.model.encode(texts, convert_to_tensor=True, normalize_embeddings=True)

    def clear(self):
        super().clear()
        self.embs = None

    def lookup(self, question: str) -> dict:
        t0 = time.perf_counter()
        q_emb = self._encode(question)
        t_embed = time.perf_counter() - t0
        t1 = time.perf_counter()
        score, best = 0.0, None
        if self.embs is not None and self.items:
            scores = self._util.cos_sim(q_emb, self.embs)[0]
            best = int(self._torch.argmax(scores))
            score = float(scores[best])
        t_search = time.perf_counter() - t1
        return self._result(score, best, t_embed, t_search, q_emb)

    def _result(self, score, best, t_embed, t_search, q_emb):
        item = self.items[best] if best is not None else {}
        return {"score": score, "sql": item.get("sql"), "question": item.get("question"),
                "correct": item.get("correct", ""), "q_emb": q_emb, "t_embed": t_embed, "t_search": t_search}

    def add(self, question: str, sql: str, q_emb=None, correct: str = ""):
        self.items.append({"question": question, "sql": sql, "correct": correct})
        row = (q_emb if q_emb is not None else self._encode(question)).unsqueeze(0)
        self.embs = row if self.embs is None else self._torch.cat([self.embs, row], dim=0)
        self._save()


class BertScoreCache(_CacheBase):
    """BERTScore F1: η νέα ερώτηση συγκρίνεται με κάθε αποθηκευμένη, ζευγάρι-ζευγάρι."""

    def __init__(self, path: str, lang: str = BERT_LANG, rescale: bool = BERT_RESCALE_WITH_BASELINE):
        super().__init__(path)
        from bert_score import BERTScorer
        self.scorer = BERTScorer(lang=lang, rescale_with_baseline=rescale)
        self.scorer.score(["warm up"], ["warm up"])
        self._load_items()

    def describe(self) -> dict:
        return {"similarity": "bertscore", "bertscore_hash": getattr(self.scorer, "hash", None)}

    def lookup(self, question: str) -> dict:
        """Όλος ο χρόνος καταγράφεται στο t_search (δεν υπάρχει ξεχωριστό encoding)."""
        t0 = time.perf_counter()
        score, best = 0.0, None
        if self.items:
            refs = [it["question"] for it in self.items]
            _, _, f1 = self.scorer.score([question] * len(refs), refs)
            best = int(f1.argmax())
            score = float(f1[best])
        t_search = time.perf_counter() - t0
        item = self.items[best] if best is not None else {}
        return {"score": score, "sql": item.get("sql"), "question": item.get("question"),
                "correct": item.get("correct", ""), "q_emb": None, "t_embed": 0.0, "t_search": t_search}

    def add(self, question: str, sql: str, q_emb=None, correct: str = ""):
        self.items.append({"question": question, "sql": sql, "correct": correct})
        self._save()


# =========================================================
# 6. ΚΕΝΤΡΙΚΗ ΡΟΗ ΑΝΑ ΕΡΩΤΗΣΗ
# =========================================================
_gt_results: dict = {}


def ground_truth_result(idx: int, ground_truth: dict) -> dict | None:
    gt_sql = ground_truth.get(str(idx))
    if not gt_sql:
        return None
    if idx not in _gt_results:
        _gt_results[idx] = execute_sql(gt_sql, FINAL_MAX_ROWS)
    return _gt_results[idx]


def process_question(idx: int, question: str, cache, ground_truth: dict, cfg: argparse.Namespace) -> dict:
    print(f"\n{'=' * 50}\n[ΕΡΩΤΗΣΗ {idx}]: {question}")

    # --- T_cache = T_embed + T_search ---
    if cache is not None:
        lk = cache.lookup(question)
    else:
        lk = {"score": 0.0, "sql": None, "question": None, "correct": "", "q_emb": None,
              "t_embed": 0.0, "t_search": 0.0}
    t_cache = lk["t_embed"] + lk["t_search"]
    score = lk["score"]

    # --- Απόφαση πολιτικής ---
    guard = ""
    hint = None
    reuse = False
    if cache is None:
        match_type = "Fixed Examples" if cfg.examples else "No-Cache"
    elif score >= cfg.exact_threshold:
        if cfg.exact_policy == "reuse":
            match_type, reuse = "Exact Match", True
        elif cfg.exact_policy == "hint":
            match_type, hint = "Exact Match (as hint)", lk["sql"]
        else:  # guarded
            reasons = cache_guard.compare(question, lk["question"])
            if reasons:
                guard = "blocked: " + " | ".join(reasons)
                match_type, hint = "Exact→Similar (guard)", lk["sql"]
            else:
                guard = "passed"
                match_type, reuse = "Exact Match", True
    elif score >= cfg.similar_threshold:
        match_type, hint = "Similar Match", lk["sql"]
    else:
        match_type = "Zero-Shot"
    print(f"{'🟢' if reuse else '🟡' if hint else '🔴'} {match_type} ({score:.3f}) {guard}")

    # --- T_llm ---
    t_llm = 0.0
    agent = {"steps": 0, "finished": True, "hit_step_limit": False, "repeated_stop": False, "timeout": False,
             "id_rejections": 0, "format_retries": 0, "unverified_ids": [],
             "peak_context_tokens": "", "output_tokens": "", "conversation_chars": ""}
    if reuse:
        final_sql = lk["sql"]
    else:
        t0 = time.perf_counter()
        agent = generate_sql_agent(question, hint_sql=hint, seed=cfg.seed, examples=cfg.examples)
        t_llm = time.perf_counter() - t0
        final_sql = agent["sql"]

    # --- T_db ---
    t0 = time.perf_counter()
    res = execute_sql(final_sql, FINAL_MAX_ROWS)
    t_db = time.perf_counter() - t0

    if not res["ok"]:
        status = "error"
    elif len(res["rows"]) == 0:
        status = "empty"
    else:
        status = "ok"

    # Ορθότητα: εκτός μέτρησης χρόνου. Ίδιος κανόνας NA είτε το SQL του agent έτρεξε είτε όχι.
    verdict = judge(ground_truth_result(idx, ground_truth), res)

    # --- Αποθήκευση στην cache ---
    # Πάντα: μόνο SQL που έτρεξε με αποτέλεσμα, που ο agent ολοκλήρωσε κανονικά (όχι μετά από όριο βημάτων,
    # βρόχο ή timeout), και που δεν περιέχει IDs τα οποία ο agent δεν βρήκε με αναζήτηση τίτλου/ονόματος.
    # --cache-policy verified (προεπιλογή): επιπλέον μόνο αν το αποτέλεσμα είναι σωστό (strict) σε σχέση με
    # το ground truth, ώστε η cache να μη διαδίδει λάθη. Αντιστοιχεί σε cache όπου αποθηκεύονται μόνο
    # επιβεβαιωμένες απαντήσεις. --cache-policy unverified: χωρίς αυτόν τον έλεγχο (για σύγκριση).
    added = False
    if cache is not None and (status == "ok" or (status == "empty" and CACHE_EMPTY_RESULTS)):
        if agent["finished"] and not agent["unverified_ids"]:
            if cfg.cache_policy == "unverified" or verdict["strict"] == "Yes":
                cache.add(question, final_sql, lk["q_emb"], correct=verdict["strict"])
                added = True

    preview = str(res["rows"])[:200] if res["ok"] else f"Database Error: {res['error']}"
    print(f" [ΑΠΟΤΕΛΕΣΜΑ/{status}]: {preview}")
    print(f" Χρόνοι: Cache={t_cache:.4f}s | LLM={t_llm:.3f}s | DB={t_db:.4f}s | steps={agent['steps']} "
          f"| strict={verdict['strict']} lenient={verdict['lenient']} | context={agent['peak_context_tokens']} tokens")

    yn = lambda b: "Yes" if b else "No"  # noqa: E731
    return {
        "Question": question,
        "Match Type": match_type,
        "Similarity Score": round(score, 3),
        "Cached Question": lk["question"] or "",
        "Guard": guard,
        "Cache Size": len(cache.items) if cache is not None else 0,
        "T_embed (s)": round(lk["t_embed"], 5),
        "T_search (s)": round(lk["t_search"], 6),
        "T_cache (s)": round(t_cache, 5),
        "T_llm (s)": round(t_llm, 3),
        "T_db (s)": round(t_db, 4),
        "T_total (s)": round(t_cache + t_llm + t_db, 3),
        "ReAct Steps": agent["steps"],
        "Hit Step Limit": yn(agent["hit_step_limit"]),
        "Repeated-Query Stop": yn(agent["repeated_stop"]),
        "Ollama Timeout": yn(agent["timeout"]),
        "ID Rejections": agent["id_rejections"],
        "Format Retries": agent["format_retries"],
        "Unverified IDs": " ".join(agent["unverified_ids"]),
        "Added To Cache": yn(added),
        # Ήταν σωστή (strict) η ερώτηση της cache από την οποία ήρθε το SQL (reuse ή hint);
        "Cached Entry Correct": lk["correct"] if (reuse or hint) else "",
        "Rows": len(res["rows"]),
        "Status": status,
        "Correct (strict)": verdict["strict"],
        "Correct (lenient)": verdict["lenient"],
        "Peak Context Tokens": agent["peak_context_tokens"],
        "Output Tokens": agent["output_tokens"],
        "Conversation Chars": agent["conversation_chars"],
        "Final SQL": " ".join((final_sql or "").split()),
    }


# =========================================================
# 7. ΑΝΑΠΑΡΑΓΩΓΙΜΟΤΗΤΑ: εκδόσεις και digest μοντέλου
# =========================================================
PACKAGES = ["ollama", "psycopg2-binary", "psycopg2", "sentence-transformers", "torch", "transformers", "bert-score"]


def package_versions() -> dict:
    out = {}
    for p in PACKAGES:
        try:
            out[p] = importlib.metadata.version(p)
        except importlib.metadata.PackageNotFoundError:
            pass
    return out


def ollama_model_digest(model: str) -> str | None:
    try:
        resp = _ollama.list()
    except Exception:  # noqa: BLE001
        return None
    models = getattr(resp, "models", None)
    if models is None and isinstance(resp, dict):
        models = resp.get("models", [])
    wanted = model if ":" in model else f"{model}:latest"
    for m in models or []:
        name = getattr(m, "model", None) or (m.get("model") or m.get("name") if isinstance(m, dict) else None)
        digest = getattr(m, "digest", None) or (m.get("digest") if isinstance(m, dict) else None)
        if name in (model, wanted):
            return digest
    return None


def ollama_runtime(model: str) -> dict:
    """Έκδοση του Ollama και μέγεθος context (num_ctx) με το οποίο είναι φορτωμένο το μοντέλο, αν διαβάζονται."""
    out = {"ollama_version": None, "context_length": None}
    try:
        out["ollama_version"] = _ollama._client.get("/api/version").json().get("version")
        wanted = model if ":" in model else f"{model}:latest"
        for m in _ollama._client.get("/api/ps").json().get("models") or []:
            if m.get("name") == wanted:
                out["context_length"] = m.get("context_length")
    except Exception:  # noqa: BLE001  μόνο πληροφοριακό: δεν πρέπει να χαλάσει ένα run
        pass
    return out


# =========================================================
# 8. ΠΕΙΡΑΜΑΤΙΚΗ ΡΟΥΤΙΝΑ
# =========================================================
def load_questions(path: str) -> list[str]:
    with open(path, "r", encoding="utf-8") as f:
        return [s.strip() for s in f if s.strip() and not s.strip().startswith("#")]


def load_json(path: str) -> dict:
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return {str(k): v for k, v in json.load(f).items()}
    return {}


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", choices=["cache", "nocache", "fixed"], default="cache",
                   help="cache: semantic cache (cold start). nocache: zero-shot σε κάθε ερώτηση (baseline). "
                        "fixed: χωρίς cache, με τα ίδια σταθερά σωστά παραδείγματα SQL σε κάθε ερώτηση (baseline).")
    p.add_argument("--examples", dest="examples_file", default=EXAMPLES_FILE,
                   help="αρχείο με τα παραδείγματα του --mode fixed")
    p.add_argument("--similarity", choices=["cosine", "bertscore"], default="cosine",
                   help="μέτρο ομοιότητας της cache (αγνοείται στο nocache)")
    p.add_argument("--exact-policy", choices=["guarded", "hint", "reuse"], default="guarded",
                   help="τι γίνεται όταν score >= exact threshold. guarded: επαναχρησιμοποίηση μόνο αν ταιριάζουν "
                        "οντότητες, αριθμοί και συνθήκες, αλλιώς hint. hint: πάντα hint. reuse: όπως στο αρχικό "
                        "πείραμα (επαναχρησιμοποίηση χωρίς έλεγχο).")
    p.add_argument("--cache-policy", choices=["verified", "unverified"], default="verified",
                   help="verified: στη cache μπαίνει μόνο SQL με σωστό αποτέλεσμα (strict). "
                        "unverified: χωρίς αυτόν τον έλεγχο, για να φανεί πόσα λάθη διαδίδονται")
    p.add_argument("--exact-threshold", type=float, default=None)
    p.add_argument("--similar-threshold", type=float, default=None)
    p.add_argument("--thresholds-file", default=None,
                   help="JSON από το tune_thresholds.py. Προεπιλογή: thresholds_<similarity>.json")
    p.add_argument("--runs", type=int, default=1, help="πόσες επαναλήψεις (η καθεμία με άδεια cache)")
    p.add_argument("--first-run", type=int, default=1, help="αριθμός του πρώτου run (για συνέχιση)")
    p.add_argument("--seed", type=int, default=None, help="seed του Ollama (προαιρετικό)")
    p.add_argument("--model", default=MODEL_NAME,
                   help="μοντέλο Ollama. Αν δεν είναι το προεπιλεγμένο, το όνομά του μπαίνει στα αρχεία του run")
    p.add_argument("--db-label", default="IMDb",
                   help="πώς περιγράφεται η βάση στο LLM (η βάση επιλέγεται με το PGDATABASE)")
    p.add_argument("--expected-model-digest", default=None,
                   help="αν δοθεί, το run σταματά όταν το digest του μοντέλου στο Ollama είναι διαφορετικό")
    p.add_argument("--embedding-revision", default=None, help="git revision του embedding model (pinning)")
    p.add_argument("--questions", default=QUESTIONS_FILE)
    p.add_argument("--ground-truth", default=GROUND_TRUTH_FILE)
    p.add_argument("--meta", default=META_FILE)
    p.add_argument("--limit", type=int, default=None, help="μόνο οι πρώτες N ερωτήσεις (για γρήγορο έλεγχο)")
    p.add_argument("--results-dir", default=RESULTS_DIR)
    p.add_argument("--tag", default="", help="επίθημα στο όνομα της ρύθμισης (π.χ. 'tuned')")
    p.add_argument("--keep-cache", action="store_true", help="μη διαγράψεις την cache στην αρχή (warm start)")
    p.add_argument("--sleep", type=float, default=2.0, help="παύση μεταξύ ερωτήσεων (s)")
    p.add_argument("--allow-unsafe-role", action="store_true",
                   help="συνέχισε ακόμα κι αν ο ρόλος της βάσης έχει δικαιώματα εγγραφής (δεν συνιστάται)")
    args = p.parse_args(argv)

    # Όρια: από το tune_thresholds.py. Αν δεν δοθεί αρχείο, χρησιμοποιείται αυτόματα το
    # thresholds_<similarity>.json (ή thresholds_<similarity>_reuse.json για --exact-policy reuse).
    thr = {}
    args.thresholds_source = "command line"
    if args.mode == "cache" and (args.exact_threshold is None or args.similar_threshold is None):
        if not args.thresholds_file:
            suffix = "_reuse" if args.exact_policy == "reuse" else ""
            args.thresholds_file = f"thresholds_{args.similarity}{suffix}.json"
        if not os.path.exists(args.thresholds_file):
            extra = " --exact-policy reuse" if args.exact_policy == "reuse" else ""
            sys.exit(f"Δεν βρέθηκε το {args.thresholds_file}. Τρέξε πρώτα: "
                     f"python tune_thresholds.py --similarity {args.similarity}{extra}")
        with open(args.thresholds_file, encoding="utf-8") as f:
            thr = json.load(f)
        args.thresholds_source = args.thresholds_file
        tuned_for = thr.get("exact_policy", "guarded")
        if tuned_for != ("reuse" if args.exact_policy == "reuse" else "guarded"):
            print(f"⚠️ Τα όρια του {args.thresholds_file} βαθμονομήθηκαν για --exact-policy {tuned_for}, "
                  f"όχι για {args.exact_policy}.")
    if args.exact_threshold is None:
        args.exact_threshold = float(thr.get("exact", EXACT_MATCH_LIMIT))
    if args.similar_threshold is None:
        args.similar_threshold = float(thr.get("similar", SIMILAR_MATCH_LIMIT))

    args.examples = None
    if args.mode == "fixed":
        with open(args.examples_file, encoding="utf-8") as f:
            args.examples = json.load(f)
        if not args.examples:
            sys.exit(f"Το {args.examples_file} δεν έχει παραδείγματα.")

    if args.mode == "nocache":
        args.config = "nocache"
    elif args.mode == "fixed":
        args.config = "fixed_examples"
    else:
        args.config = args.similarity + ("" if args.exact_policy == "guarded" else f"_{args.exact_policy}")
        args.config += f"_{args.cache_policy}"
    # Άλλο μοντέλο: δικά του αρχεία, ώστε να μη γραφτούν πάνω στα αποτελέσματα του Qwen.
    if args.model not in (MODEL_NAME, MODEL_NAME.removesuffix(":latest")):
        args.config += "_" + re.sub(r"[^\w.]+", "-", args.model.removesuffix(":latest"))
    if args.tag:
        args.config += f"_{args.tag}"
    return args


def main(argv=None):
    global _ollama, MODEL_NAME
    args = parse_args(argv)
    MODEL_NAME = args.model
    # Η περιγραφή του εργαλείου στέλνεται στο LLM: σε άλλη βάση δεν πρέπει να λέει IMDb.
    query_database.__doc__ = query_database.__doc__.replace("IMDb", args.db_label)

    if "PGUSER" not in os.environ:
        sys.exit("Όρισε τα PGUSER και PGPASSWORD ως environment variables (προαιρετικά PGDATABASE, PGHOST, PGPORT).")

    problems = verify_read_only_role()
    if problems:
        msg = "Ο ρόλος της βάσης ΔΕΝ είναι read-only:\n  - " + "\n  - ".join(problems)
        msg += "\nΔημιούργησε ρόλο μόνο με SELECT με το sql/create_readonly_role.sql και σύνδεσου με αυτόν."
        if not args.allow_unsafe_role:
            sys.exit(msg)
        print("⚠️ " + msg + "\n(συνεχίζω λόγω --allow-unsafe-role)")

    _ollama = ollama.Client(timeout=OLLAMA_TIMEOUT_S)
    digest = ollama_model_digest(MODEL_NAME)
    if digest is None:
        sys.exit(f"Το μοντέλο {MODEL_NAME} δεν βρέθηκε στο Ollama. Έλεγξε ότι το Ollama τρέχει και κάνε: "
                 f"ollama pull {MODEL_NAME}")
    if args.expected_model_digest and (digest or "").removeprefix("sha256:") != \
            args.expected_model_digest.removeprefix("sha256:"):
        sys.exit(f"Το digest του μοντέλου {MODEL_NAME} είναι {digest}, αναμενόταν {args.expected_model_digest}.")

    try:
        questions = load_questions(args.questions)
    except FileNotFoundError:
        sys.exit(f"Σφάλμα: Δεν βρέθηκε το αρχείο {args.questions}!")
    if args.limit:
        questions = questions[: args.limit]
    ground_truth = load_json(args.ground_truth)
    meta = load_json(args.meta)

    os.makedirs(args.results_dir, exist_ok=True)
    cache = None
    for run in range(args.first_run, args.first_run + args.runs):
        stem = os.path.join(args.results_dir, f"{args.config}_run{run}")
        cache_path = os.path.join(args.results_dir, "cache", f"{args.config}_run{run}.json")
        if args.mode == "cache":
            if cache is None:
                print("Φόρτωση του μοντέλου ομοιότητας...")
                cache = (CosineCache(cache_path, EMBEDDING_MODEL_NAME, args.embedding_revision)
                         if args.similarity == "cosine" else BertScoreCache(cache_path))
            cache.path = cache_path
            if not args.keep_cache:
                print("[INIT] Cold Start: άδεια cache.")
                cache.clear()

        run_meta = {
            "config": args.config, "run": run, "started": dt.datetime.now().isoformat(timespec="seconds"),
            "mode": args.mode, "similarity": args.similarity if args.mode == "cache" else None,
            "exact_policy": args.exact_policy if args.mode == "cache" else None,
            "cache_policy": args.cache_policy if args.mode == "cache" else None,
            "exact_threshold": args.exact_threshold, "similar_threshold": args.similar_threshold,
            "thresholds_source": args.thresholds_source if args.mode == "cache" else None,
            "ollama_model": MODEL_NAME, "ollama_model_digest": digest, "seed": args.seed,
            "temperature": 0.0, "num_predict": NUM_PREDICT, "max_agent_steps": MAX_AGENT_STEPS,
            "embedding_revision": args.embedding_revision,
            "cache_backend": cache.describe() if cache is not None else None,
            "database": os.environ.get("PGDATABASE", "imdb"),
            "fixed_examples": args.examples,
            "questions_file": args.questions, "n_questions": len(questions),
            "python": platform.python_version(), "packages": package_versions(),
        }
        if args.mode == "cache":
            print(f"[INIT] Όρια: exact={args.exact_threshold:.4f} similar={args.similar_threshold:.4f} "
                  f"({args.thresholds_source})")
        print(f"\n[RUN {run}] {args.config} | {len(questions)} ερωτήσεις | ground truth: {len(ground_truth)} "
              f"| model digest: {digest}")

        with open(stem + ".csv", "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(CSV_COLUMNS)
        t_start = time.perf_counter()
        for idx, q in enumerate(questions, start=1):
            row = process_question(idx, q, cache, ground_truth, args)
            row.update({"Run": run, "Question ID": idx, "Group": meta.get(str(idx), {}).get("group", "")})
            with open(stem + ".csv", "a", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow([row[c] for c in CSV_COLUMNS])
            time.sleep(args.sleep)

        run_meta["finished"] = dt.datetime.now().isoformat(timespec="seconds")
        run_meta.update(ollama_runtime(MODEL_NAME))   # στο τέλος, που το μοντέλο είναι φορτωμένο
        run_meta["wall_time_s"] = round(time.perf_counter() - t_start, 1)
        with open(stem + ".meta.json", "w", encoding="utf-8") as f:
            json.dump(run_meta, f, indent=2, ensure_ascii=False)
        print(f"\n✅ Run {run} ολοκληρώθηκε: '{stem}.csv'")

    print("\nΓια σύνοψη όλων των runs: python summarize.py")


if __name__ == "__main__":
    main()
