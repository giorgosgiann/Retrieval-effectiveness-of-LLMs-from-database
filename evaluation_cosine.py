
import argparse
import csv
import json
import os
import re
import sys
import time

import ollama
import psycopg2
import torch
from sentence_transformers import SentenceTransformer, util

# =========================================================
# 1. ΡΥΘΜΙΣΕΙΣ
# =========================================================
EXACT_MATCH_LIMIT = 0.92
SIMILAR_MATCH_LIMIT = 0.60

MODEL_NAME = "qwen2.5:latest"
EMBEDDING_MODEL_NAME = "all-MiniLM-L6-v2"

CACHE_FILE = "semantic_cache.json"
RESULTS_FILE = "benchmark_results.csv"
QUESTIONS_FILE = "benchmark_questions.txt"
GROUND_TRUTH_FILE = "ground_truth.json"   # προαιρετικό: {"1": "SELECT ...", "2": "..."}

MAX_AGENT_STEPS = 15
MAX_REPEATED_QUERIES = 2      # ίδιο ερώτημα ξανά και ξανά -> διακοπή του βρόχου
NUM_PREDICT = 1024            # όριο tokens ανά απάντηση (αποτρέπει ατέρμονη παραγωγή)
OLLAMA_TIMEOUT_S = 180        # timeout ανά κλήση στο Ollama
TOOL_MAX_ROWS = 50            # γραμμές που βλέπει το LLM στην εξερεύνηση
FINAL_MAX_ROWS = 1000         # γραμμές του τελικού αποτελέσματος
TOOL_RESULT_MAX_CHARS = 3000  # όριο μεγέθους tool output προς το LLM
STATEMENT_TIMEOUT_MS = 30000
CACHE_EMPTY_RESULTS = False   # True: αποθήκευση και SQL που επέστρεψε 0 γραμμές

_ollama = ollama.Client(timeout=OLLAMA_TIMEOUT_S)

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

# =========================================================
# 3. ΒΑΣΗ ΔΕΔΟΜΕΝΩΝ (read-only) & ΕΡΓΑΛΕΙΟ ΤΟΥ AGENT
# =========================================================
_conn = None
_READ_ONLY_RE = re.compile(r"(?is)^\s*(select|with)\b")


def _get_conn():
    """Μία κοινή σύνδεση. Read-only συνεδρία + timeout. autocommit ώστε ένα λάθος να μη μπλοκάρει τα επόμενα."""
    global _conn
    if _conn is None or _conn.closed:
        _conn = psycopg2.connect(
            dbname=os.environ.get("PGDATABASE", "imdb"),
            user=os.environ["PGUSER"],
            password=os.environ["PGPASSWORD"],
            host=os.environ.get("PGHOST", "localhost"),
            port=os.environ.get("PGPORT", "5432"),
            options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS} -c default_transaction_read_only=on",
        )
        _conn.autocommit = True
    return _conn


def execute_sql(sql: str, max_rows: int) -> dict:
    """Εκτελεί ΜΟΝΟ ένα SELECT/WITH. Επιστρέφει {'ok', 'rows', 'error'}."""
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        return {"ok": False, "rows": [], "error": "empty SQL"}
    if not _READ_ONLY_RE.match(sql):
        return {"ok": False, "rows": [], "error": "only SELECT queries are allowed"}
    if ";" in sql:
        return {"ok": False, "rows": [], "error": "multiple statements are not allowed"}
    try:
        with _get_conn().cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchmany(max_rows)
        return {"ok": True, "rows": rows, "error": None}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "rows": [], "error": str(e).strip()}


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
# 4. ΕΞΑΓΩΓΗ SQL ΑΠΟ "CHATTY" ΕΞΟΔΟΥΣ
# =========================================================
_SQL_START_RE = re.compile(r"(WITH\s+\w+\s+AS\s*\(|SELECT\b)", re.IGNORECASE)


def extract_sql(text: str) -> str:
    if not text:
        return ""
    text = text.replace("</tool_call>", "")
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        text = m.group(1)
    m = _SQL_START_RE.search(text)
    if not m:
        return ""
    text = text[m.start():]
    if ";" in text:
        text = text.split(";")[0]
    return text.replace("```", "").strip()


# =========================================================
# 5. AGENT (ReAct)
# =========================================================
def generate_sql_agent(user_question: str, hint_sql: str | None = None) -> dict:
    if hint_sql:
        prompt_content = (
            f"Question: {user_question}\n\n"
            f"[HINT: A similar question was previously answered with this SQL:\n```sql\n{hint_sql}\n```\n"
            f"The table and column names in this hint are real and exist in this database: reuse those exact names "
            f"instead of inventing new ones, and verify only what you still need. "
            f"You can use it as a template, but output ONLY your final SQL in ```sql ``` blocks.]"
        )
    else:
        prompt_content = user_question

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt_content},
    ]
    options = {"temperature": 0.0, "num_predict": NUM_PREDICT}

    final_text = ""
    finished = False
    aborted = False
    steps = 0
    seen: dict = {}
    repeats = 0

    for _ in range(MAX_AGENT_STEPS):
        steps += 1
        try:
            response = _ollama.chat(model=MODEL_NAME, messages=messages, tools=[query_database], options=options)
        except Exception as e:  # noqa: BLE001  (timeout, Ollama κατέβηκε κ.λπ.)
            print(f"   ⚠️ [OLLAMA ΣΦΑΛΜΑ/TIMEOUT]: {e}")
            aborted = True
            break
        msg = response["message"]
        messages.append(msg)

        tool_calls = msg.get("tool_calls")
        if not tool_calls:
            final_text = msg.get("content") or ""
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
            else:
                result = f"Database Error: unknown tool or missing 'sql_query' argument ({name})."
            messages.append({"role": "tool", "content": result, "name": name})

        if repeats >= MAX_REPEATED_QUERIES:
            print("   ⚠️ [ΔΙΑΚΟΠΗ]: ο agent επαναλαμβάνει το ίδιο ερώτημα. Ζητείται τελική απάντηση.")
            aborted = True
            break

    hit_limit = not finished
    if hit_limit:
        # Εξαντλήθηκαν τα βήματα / βρόχος / timeout: ζητάμε τελική απάντηση χωρίς tools
        messages.append({
            "role": "user",
            "content": "Stop exploring. Based on what you found, output ONLY the final SQL query in a ```sql block.",
        })
        try:
            response = _ollama.chat(model=MODEL_NAME, messages=messages, options=options)
            final_text = response["message"].get("content") or ""
        except Exception as e:  # noqa: BLE001
            print(f"   ⚠️ [OLLAMA ΣΦΑΛΜΑ/TIMEOUT στο τελικό κάλεσμα]: {e}")
            final_text = ""

    return {"sql": extract_sql(final_text), "steps": steps, "hit_limit": hit_limit, "raw": final_text}


# =========================================================
# 6. SEMANTIC CACHE (προ-υπολογισμένα embeddings)
# =========================================================
class SemanticCache:
    def __init__(self, path: str, model: SentenceTransformer):
        self.path = path
        self.model = model
        self.items: list[dict] = []
        self.embs: torch.Tensor | None = None
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                self.items = json.load(f)
            if self.items:
                self.embs = self._encode([it["question"] for it in self.items])

    def _encode(self, texts):
        return self.model.encode(texts, convert_to_tensor=True, normalize_embeddings=True)

    def clear(self):
        self.items = []
        self.embs = None
        if os.path.exists(self.path):
            os.remove(self.path)

    def lookup(self, question: str) -> dict:
        t0 = time.perf_counter()
        q_emb = self._encode(question)
        t_embed = time.perf_counter() - t0

        t1 = time.perf_counter()
        score, sql = 0.0, None
        if self.embs is not None and len(self.items) > 0:
            scores = util.cos_sim(q_emb, self.embs)[0]
            best = int(torch.argmax(scores))
            score = float(scores[best])
            sql = self.items[best]["sql"]
        t_search = time.perf_counter() - t1
        return {"score": score, "sql": sql, "q_emb": q_emb, "t_embed": t_embed, "t_search": t_search}

    def add(self, question: str, sql: str, q_emb: torch.Tensor):
        self.items.append({"question": question, "sql": sql})
        row = q_emb.unsqueeze(0)
        self.embs = row if self.embs is None else torch.cat([self.embs, row], dim=0)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.items, f, indent=4, ensure_ascii=False)


# =========================================================
# 7. ΑΞΙΟΛΟΓΗΣΗ ΟΡΘΟΤΗΤΑΣ (Execution Accuracy, προαιρετικό)
# =========================================================
def load_ground_truth(path: str) -> dict:
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return {str(k): v for k, v in json.load(f).items()}
    return {}


from decimal import Decimal

_gt_cache: dict = {}


def _tokens_of(v) -> list:
    """Κανονικοποίηση τιμής σε tokens: αριθμοί στρογγυλεύονται, λίστες 'A,B' σπάνε σε A και B."""
    if v is None:
        return []
    if isinstance(v, bool):
        return [str(v)]
    if isinstance(v, int):
        return [str(v)]
    if isinstance(v, (float, Decimal)):
        f = float(v)
        return [str(int(f))] if f.is_integer() else [f"{f:.2f}"]
    return [t.strip() for t in str(v).split(",") if t.strip()]


def result_tokens(rows) -> set:
    return {t for row in rows for v in row for t in _tokens_of(v)}


def check_correct(idx: int, gen_rows, ground_truth: dict) -> str:
    """Execution match με ανοχή σε επιπλέον στήλες και διαφορετική σειρά.

    Yes  <=> όλες οι τιμές του ground truth εμφανίζονται στο αποτέλεσμα του agent
             ΚΑΙ ο agent δεν επιστρέφει περισσότερες γραμμές από το ground truth.
    NA   <=> δεν υπάρχει (ή δεν τρέχει / είναι κενό) το ground truth.
    """
    gt_sql = ground_truth.get(str(idx))
    if not gt_sql:
        return "NA"
    if idx not in _gt_cache:
        _gt_cache[idx] = execute_sql(gt_sql, FINAL_MAX_ROWS)
    gt = _gt_cache[idx]
    if not gt["ok"] or not gt["rows"]:
        return "NA"
    ok = result_tokens(gt["rows"]) <= result_tokens(gen_rows) and len(gen_rows) <= len(gt["rows"])
    return "Yes" if ok else "No"


# =========================================================
# 8. ΚΕΝΤΡΙΚΗ ΡΟΗ ΑΝΑ ΕΡΩΤΗΣΗ
# =========================================================
def process_question(idx: int, question: str, cache: SemanticCache | None, ground_truth: dict) -> dict:
    print(f"\n{'=' * 50}\n[ΕΡΩΤΗΣΗ {idx}]: {question}")

    # --- T_cache = T_embed + T_search ---
    if cache is not None:
        lk = cache.lookup(question)
    else:
        lk = {"score": 0.0, "sql": None, "q_emb": None, "t_embed": 0.0, "t_search": 0.0}
    t_cache = lk["t_embed"] + lk["t_search"]
    score = lk["score"]

    # --- Απόφαση πολιτικής & T_llm ---
    steps, hit_limit = 0, False
    t_llm = 0.0
    if cache is None:
        match_type = "No-Cache"
        print(f"⚪ {match_type}")
        t0 = time.perf_counter()
        out = generate_sql_agent(question)
        t_llm = time.perf_counter() - t0
        final_sql, steps, hit_limit = out["sql"], out["steps"], out["hit_limit"]
    elif score >= EXACT_MATCH_LIMIT:
        match_type = "Exact Match"
        print(f"🟢 {match_type} ({score:.2f})")
        final_sql = lk["sql"]
    elif score >= SIMILAR_MATCH_LIMIT:
        match_type = "Similar Match"
        print(f"🟡 {match_type} ({score:.2f})")
        t0 = time.perf_counter()
        out = generate_sql_agent(question, hint_sql=lk["sql"])
        t_llm = time.perf_counter() - t0
        final_sql, steps, hit_limit = out["sql"], out["steps"], out["hit_limit"]
    else:
        match_type = "Zero-Shot"
        print(f"🔴 {match_type} ({score:.2f})")
        t0 = time.perf_counter()
        out = generate_sql_agent(question)
        t_llm = time.perf_counter() - t0
        final_sql, steps, hit_limit = out["sql"], out["steps"], out["hit_limit"]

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

    correct = check_correct(idx, res["rows"], ground_truth) if res["ok"] else ("No" if idx_has_gt(idx, ground_truth) else "NA")

    # --- Αποθήκευση στην cache: μόνο επιτυχημένα SQL ---
    if cache is not None and (status == "ok" or (status == "empty" and CACHE_EMPTY_RESULTS)):
        cache.add(question, final_sql, lk["q_emb"])

    preview = str(res["rows"])[:200] if res["ok"] else f"Database Error: {res['error']}"
    print(f" [ΑΠΟΤΕΛΕΣΜΑ/{status}]: {preview}")
    print(f" Χρόνοι: Cache={t_cache:.4f}s (embed={lk['t_embed']:.4f}, search={lk['t_search']:.5f}) "
          f"| LLM={t_llm:.3f}s | DB={t_db:.4f}s | steps={steps}")

    return {
        "question": question,
        "match_type": match_type,
        "similarity_score": round(score, 3),
        "cache_size": len(cache.items) if cache is not None else 0,
        "t_embed": round(lk["t_embed"], 5),
        "t_search": round(lk["t_search"], 6),
        "t_cache": round(t_cache, 5),
        "t_llm": round(t_llm, 3),
        "t_db": round(t_db, 4),
        "t_total": round(t_cache + t_llm + t_db, 3),
        "steps": steps,
        "hit_step_limit": "Yes" if hit_limit else "No",
        "rows": len(res["rows"]),
        "status": status,
        "correct": correct,
        "final_sql": " ".join((final_sql or "").split()),
    }


def idx_has_gt(idx: int, ground_truth: dict) -> bool:
    return str(idx) in ground_truth


# =========================================================
# 9. ΠΕΙΡΑΜΑΤΙΚΗ ΡΟΥΤΙΝΑ
# =========================================================
CSV_COLUMNS = [
    "Question ID", "Question", "Match Type", "Similarity Score", "Cache Size",
    "T_embed (s)", "T_search (s)", "T_cache (s)", "T_llm (s)", "T_db (s)", "T_total (s)",
    "ReAct Steps", "Hit Step Limit", "Rows", "Status", "Correct", "Final SQL",
]


def load_questions(path: str) -> list[str]:
    questions = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s and not s.startswith("#"):
                questions.append(s)
    return questions


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["cache", "nocache"], default="cache",
                        help="cache: semantic cache (cold start). nocache: zero-shot σε κάθε ερώτηση (baseline).")
    parser.add_argument("--questions", default=QUESTIONS_FILE)
    parser.add_argument("--results", default=None, help="αρχείο εξόδου CSV")
    parser.add_argument("--keep-cache", action="store_true", help="μη διαγράψεις την cache στην αρχή (warm start)")
    parser.add_argument("--sleep", type=float, default=2.0, help="παύση μεταξύ ερωτήσεων (s)")
    args = parser.parse_args()

    if "PGUSER" not in os.environ or "PGPASSWORD" not in os.environ:
        sys.exit("Όρισε τα PGUSER και PGPASSWORD ως environment variables (προαιρετικά PGDATABASE, PGHOST, PGPORT).")

    results_file = args.results or (RESULTS_FILE if args.mode == "cache" else "benchmark_results_nocache.csv")

    print("Φόρτωση του Embedding Model...")
    embedding_model = SentenceTransformer(EMBEDDING_MODEL_NAME)
    embedding_model.encode("warm-up")  # να μη μετρηθεί η πρώτη (αργή) κλήση στο T_cache

    cache = None
    if args.mode == "cache":
        cache = SemanticCache(CACHE_FILE, embedding_model)
        if not args.keep_cache:
            print("[INIT] Cold Start: διαγραφή παλιάς μνήμης...")
            cache.clear()
        else:
            print(f"[INIT] Warm Start: φορτώθηκαν {len(cache.items)} στοιχεία cache.")

    try:
        questions = load_questions(args.questions)
    except FileNotFoundError:
        sys.exit(f"Σφάλμα: Δεν βρέθηκε το αρχείο {args.questions}!")

    ground_truth = load_ground_truth(GROUND_TRUTH_FILE)
    print(f"[INIT] {len(questions)} ερωτήσεις | mode={args.mode} | ground truth: {len(ground_truth)} ερωτήσεις")

    with open(results_file, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(CSV_COLUMNS)

    for idx, q in enumerate(questions, start=1):
        m = process_question(idx, q, cache, ground_truth)
        with open(results_file, "a", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow([
                idx, m["question"], m["match_type"], m["similarity_score"], m["cache_size"],
                m["t_embed"], m["t_search"], m["t_cache"], m["t_llm"], m["t_db"], m["t_total"],
                m["steps"], m["hit_step_limit"], m["rows"], m["status"], m["correct"], m["final_sql"],
            ])
        time.sleep(args.sleep)

    print(f"\n✅ Το πείραμα ολοκληρώθηκε! Αποτελέσματα στο '{results_file}'.")


if __name__ == "__main__":
    main()
