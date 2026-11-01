import psycopg2
import ollama
import time
import json
import os
import csv
from bert_score import score as calc_bert_score

# =========================================================
# 1. ΡΥΘΜΙΣΕΙΣ ΜΝΗΜΗΣ & ΑΡΧΕΙΩΝ (BERTScore)
# =========================================================
# Το BERTScore βγάζει γενικά πολύ υψηλά νούμερα (συχνά >0.90 ακόμα και σε άσχετα)
# Οπότε προσαρμόζουμε τα όρια για να είναι δίκαιη η σύγκριση.
EXACT_MATCH_LIMIT = 0.98   
SIMILAR_MATCH_LIMIT = 0.90 

CACHE_FILE = "semantic_cache_bert.json"
RESULTS_FILE = "benchmark_results_bertscore.csv"

# Διαχείριση JSON Μνήμης
def load_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []

def save_cache_to_disk():
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache_memory, f, indent=4)

cache_memory = load_cache()

def get_similarity_score(q1: str, q2: str) -> float:
    """ 
    Υπολογίζει την ομοιότητα χρησιμοποιώντας το F1 score του BERTScore.
    Είναι πολύ πιο βαρύ υπολογιστικά από το Cosine Similarity.
    """
    # Το lang='en' φορτώνει το προεπιλεγμένο μοντέλο (roberta-large)
    P, R, F1 = calc_bert_score([q1], [q2], lang="en", verbose=False)
    return F1.item()

# =========================================================
# 2. ΤΟ SYSTEM PROMPT (Minimal)
# =========================================================
SYSTEM_PROMPT = """
You are an Autonomous PostgreSQL Database Agent. You know NOTHING about the schema.
You MUST discover everything dynamically using the 'query_database' tool. Do NOT guess table or column names.
Don't use your pre-trained knowledge. You MUST use the tool to explore the schema and data.

STEPS TO FOLLOW IN ORDER:
1. Run: SELECT table_name FROM information_schema.tables WHERE table_schema NOT IN ('information_schema', 'pg_catalog');
2. Query information_schema.columns to find the exact column names of relevant tables.
3. Run `SELECT * FROM [table_name] LIMIT 3` to see the exact data format.
4. Query the database to find the exact IDs for any names or titles mentioned in the user's prompt.
5. STOP using the tool and write the final SQL.

RULES:
- You must JOIN the necessary tables so your final output displays the actual text strings, not raw IDs.
- NEVER guess IDs (nconst/tconst) or actor names using your pre-trained knowledge. ALWAYS use the tool to search the database for the correct entity first.
- Output ONLY the final SQL query wrapped in ```sql ``` blocks. Absolutely NO conversational text.
"""

# =========================================================
# 3. ΕΡΓΑΛΕΙΟ ΣΥΝΔΕΣΗΣ ΒΑΣΗΣ & LLM
# =========================================================
def query_database(sql_query: str) -> str:
    try:
        conn = psycopg2.connect(dbname="imdb", user="johncool", password="1234", host="localhost", port="5432")
        cursor = conn.cursor()
        if any(word in sql_query.upper() for word in ["DROP", "DELETE", "UPDATE", "INSERT", "ALTER"]):
            return "ERROR: Only SELECT queries are allowed."
        cursor.execute(sql_query)
        results = cursor.fetchall()
        conn.close()
        return str(results)
    except Exception as e:
        return f"Database Error: {e}"

def generate_sql_agent(user_question, hint_sql=None):
    if hint_sql:
        prompt_content = f"Question: {user_question}\n\n[HINT: A similar question was previously answered with this SQL:\n```sql\n{hint_sql}\n```\nYou can use it as a template, but output ONLY your final SQL in ```sql ``` blocks.]"
    else:
        prompt_content = user_question

    messages = [{'role': 'system', 'content': SYSTEM_PROMPT}, {'role': 'user', 'content': prompt_content}]
    
    for step in range(15):
        response = ollama.chat(model='qwen2.5:latest', messages=messages, tools=[query_database],options={'temperature': 0.0})
        messages.append(response['message'])
        if not response['message'].get('tool_calls'):
            break
        for tool_call in response['message']['tool_calls']:
            if tool_call['function']['name'] == 'query_database':
                exploration_query = tool_call['function']['arguments']['sql_query']                   
                # --- Τυπώνει την εξερεύνηση στην οθόνη ---
                print(f"    [ΕΞΕΡΕΥΝΗΣΗ]: {exploration_query}")    
                db_result = query_database(exploration_query)
                messages.append({'role': 'tool', 'content': db_result, 'name': 'query_database'})
    
    final_output = response['message']['content'].strip()
    if "```sql" in final_output:
        sql_query = final_output.split("```sql")[1].split("```")[0].strip()
    elif "```" in final_output:
        sql_query = final_output.split("```")[1].strip()
    else:
        sql_query = final_output
        
    sql_query = sql_query.replace("</tool_call>", "").strip()
    if sql_query.startswith("sql"): sql_query = sql_query[3:].strip()
    return sql_query

# =========================================================
# 4. Η ΚΕΝΤΡΙΚΗ ΡΟΗ
# =========================================================
def process_question(user_question):
    print(f"\n{'='*50}\n[ΕΡΩΤΗΣΗ]: {user_question}")
    
    # --- T_cache ---
    t_cache_start = time.time()
    best_score = 0.0
    best_sql = None
    for item in cache_memory:
        score = get_similarity_score(user_question, item["question"])
        if score > best_score:
            best_score = score
            best_sql = item["sql"]
    t_cache = time.time() - t_cache_start
    
    # --- T_llm ---
    t_llm_start = time.time()
    match_type = ""
    
    if best_score >= EXACT_MATCH_LIMIT:
        match_type = "Exact Match"
        print(f"🟢 {match_type} ({best_score:.3f})")
        final_sql = best_sql
        t_llm = 0.0
    elif best_score >= SIMILAR_MATCH_LIMIT:
        match_type = "Similar Match"
        print(f"🟡 {match_type} ({best_score:.3f})")
        final_sql = generate_sql_agent(user_question, hint_sql=best_sql)
        t_llm = time.time() - t_llm_start
    else:
        match_type = "Zero-Shot"
        print(f"🔴 {match_type} ({best_score:.3f})")
        final_sql = generate_sql_agent(user_question, hint_sql=None)
        t_llm = time.time() - t_llm_start

    # --- T_db ---
    t_db_start = time.time()
    final_answer = query_database(final_sql)
    t_db = time.time() - t_db_start
    
# --- Αποθήκευση ---
    if "Database Error" not in final_answer:
        cache_memory.append({"question": user_question, "sql": final_sql})
        save_cache_to_disk()

    # --- ΠΡΟΣΘΗΚΗ: Τυπώνουμε τους πρώτους 200 χαρακτήρες του αποτελέσματος ---
    print(f" [ΑΠΟΤΕΛΕΣΜΑ]: {final_answer[:200]}...") 
    
    print(f" Χρόνοι: Cache={t_cache:.3f}s | LLM={t_llm:.3f}s | DB={t_db:.3f}s")
    
    return {
        "question": user_question,
        "match_type": match_type,
        "similarity_score": round(best_score, 3),
        "t_cache": round(t_cache, 4),
        "t_llm": round(t_llm, 3),
        "t_db": round(t_db, 4),
        "error": "Yes" if "Database Error" in final_answer else "No"
    }

# =========================================================
# 5. ΠΕΙΡΑΜΑΤΙΚΗ ΡΟΥΤΙΝΑ (AUTOMATION & CSV EXPORT)
# =========================================================
if __name__ == "__main__":
    print("\n[INIT] Εκκίνηση Πειράματος: Διαγραφή παλιάς μνήμης (Cold Start)...")
    
    # Σβήνουμε το JSON
    if os.path.exists(CACHE_FILE):
        os.remove(CACHE_FILE)
    cache_memory = [] 
    
    # Σβήνουμε το ΠΑΛΙΟ EXCEL
    if os.path.exists(RESULTS_FILE):
        os.remove(RESULTS_FILE)
    
    # ΔΗΜΙΟΥΡΓΙΑ ΝΕΟΥ CSV
    with open(RESULTS_FILE, mode='w', newline='', encoding='utf-8') as file:
        writer = csv.writer(file)
        writer.writerow(["Question ID", "Question", "Match Type", "Similarity Score", "T_cache (s)", "T_llm (s)", "T_db (s)", "Database Error"])

    # --- ΝΕΑ ΛΟΓΙΚΗ: Διαβάζουμε τις ερωτήσεις από το αρχείο TXT ---
    dataset_filepath = "benchmark_questions.txt"
    benchmark_dataset = []
    
    try:
        with open(dataset_filepath, "r", encoding="utf-8") as f:
            for line in f:
                stripped_line = line.strip()
                # Αγνοούμε κενές γραμμές και όσες ξεκινάνε με #
                if stripped_line and not stripped_line.startswith("#"):
                    benchmark_dataset.append(stripped_line)
    except FileNotFoundError:
        print(f"Σφάλμα: Δεν βρέθηκε το αρχείο {dataset_filepath}!")
        exit()

    print(f"[INIT] Φορτώθηκαν επιτυχώς {len(benchmark_dataset)} ερωτήσεις από το αρχείο.")
    print(f"[INIT] Ξεκινάει η αξιολόγηση...\n")
    
    # --- ΕΚΤΕΛΕΣΗ ΛΟΥΠΑΣ ---
    for idx, q in enumerate(benchmark_dataset, start=1):
        metrics = process_question(q)
        
        with open(RESULTS_FILE, mode='a', newline='', encoding='utf-8') as file:
            writer = csv.writer(file)
            writer.writerow([
                idx, metrics["question"], metrics["match_type"], 
                metrics["similarity_score"], metrics["t_cache"], 
                metrics["t_llm"], metrics["t_db"], metrics["error"]
            ])
            
        time.sleep(2)

    print(f"\n Το πείραμα ολοκληρώθηκε! Τα αποτελέσματα σώθηκαν στο '{RESULTS_FILE}'.")