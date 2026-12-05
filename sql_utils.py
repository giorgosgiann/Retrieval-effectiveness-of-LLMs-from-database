"""Βοηθητικά για το SQL: εξαγωγή από την έξοδο του LLM, έλεγχος read-only, εύρεση IMDb IDs.

Όλα είναι καθαρές συναρτήσεις (χωρίς βάση ή LLM), ώστε να ελέγχονται με τα tests.
"""
from __future__ import annotations

import re

# =========================================================
# Σάρωση SQL: αγνοεί strings, quoted identifiers, σχόλια, dollar quotes
# =========================================================
_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


def _scan(sql: str):
    """Generator: (θέση, χαρακτήρας) για κάθε χαρακτήρα ΕΚΤΟΣ strings/σχολίων.

    Μέσα σε literal/σχόλιο δεν επιστρέφει τίποτα. Έτσι ένα ';' ή μια λέξη-κλειδί
    μέσα σε 'κείμενο' δεν μετράει.
    """
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c == "'":  # string literal, '' = escaped quote
            i += 1
            while i < n:
                if sql[i] == "'" and i + 1 < n and sql[i + 1] == "'":
                    i += 2
                elif sql[i] == "'":
                    i += 1
                    break
                else:
                    i += 1
            continue
        if c == '"':  # quoted identifier
            j = sql.find('"', i + 1)
            i = n if j < 0 else j + 1
            continue
        if c == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c == "/" and sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c == "$":
            m = _DOLLAR_TAG_RE.match(sql, i)
            if m:
                tag = m.group(0)
                j = sql.find(tag, m.end())
                i = n if j < 0 else j + len(tag)
                continue
        yield i, c
        i += 1


def first_statement(sql: str) -> str:
    """Κόβει στο πρώτο ';' που ΔΕΝ βρίσκεται μέσα σε string ή σχόλιο."""
    for i, c in _scan(sql):
        if c == ";":
            return sql[:i]
    return sql


def code_only(sql: str) -> str:
    """Το SQL χωρίς strings και σχόλια (αντικαθίστανται με κενό). Για έλεγχο λέξεων-κλειδιών."""
    out = [" "] * len(sql)
    for i, c in _scan(sql):
        out[i] = c
    return "".join(out)


def has_multiple_statements(sql: str) -> bool:
    body = sql.strip()
    while body.endswith(";"):
        body = body[:-1].rstrip()
    return any(c == ";" for _, c in _scan(body))


# =========================================================
# Εξαγωγή SQL από "φλύαρη" έξοδο LLM
# =========================================================
_FENCE_RE = re.compile(r"```[ \t]*(?:sql|postgresql|postgres)?[ \t]*\n?(.*?)```", re.DOTALL | re.IGNORECASE)
# Αρχή ερωτήματος: WITH (και WITH RECURSIVE, CTE με λίστα στηλών κ.λπ.) ή SELECT.
_SQL_START_RE = re.compile(r"\b(WITH|SELECT)\b", re.IGNORECASE)
_SQL_START_UPPER_RE = re.compile(r"\b(WITH|SELECT)\b")


def extract_sql(text: str) -> str:
    """Βγάζει το τελικό SQL από την απάντηση του agent.

    1. Αν υπάρχει μπλοκ ```sql ...```, κρατά το πρώτο που περιέχει WITH/SELECT.
    2. Ξεκινά από το πρώτο WITH ή SELECT (ώστε ένα WITH RECURSIVE ή CTE με λίστα
       στηλών να μη χάνεται και να μην πέφτουμε σε εσωτερικό SELECT).
    3. Κόβει στο πρώτο ';' εκτός strings/σχολίων.
    """
    if not text:
        return ""
    text = text.replace("</tool_call>", "")
    blocks = [b for b in _FENCE_RE.findall(text) if _SQL_START_RE.search(b)]
    if blocks:
        text = blocks[0]
        m = _SQL_START_RE.search(text)
    else:
        # Χωρίς μπλοκ κώδικα: πρώτα με κεφαλαία (SELECT/WITH σπάνια γράφονται έτσι
        # μέσα σε κείμενο, ενώ το "select" μπορεί να είναι απλό ρήμα), μετά χωρίς διάκριση.
        m = _SQL_START_UPPER_RE.search(text) or _SQL_START_RE.search(text)
    if not m:
        return ""
    text = text[m.start():]
    text = first_statement(text)
    return text.replace("```", "").strip()


# =========================================================
# Έλεγχος read-only (πρώτη γραμμή άμυνας: η πραγματική προστασία είναι
# η read-only συναλλαγή και ο ρόλος με μόνο SELECT, βλ. evaluate.py)
# =========================================================
_READ_ONLY_START_RE = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
_FORBIDDEN_RE = re.compile(
    r"\b(insert|update|delete|merge|truncate|alter|drop|create|grant|revoke|copy|call|do|vacuum|analyze|"
    r"reindex|cluster|lock|listen|notify|refresh|comment|security|reset|set|begin|commit|rollback|"
    r"set_config|pg_terminate_backend|pg_cancel_backend|pg_reload_conf|pg_read_file|pg_read_binary_file|"
    r"pg_ls_dir|pg_stat_file|lo_import|lo_export|dblink\w*|pg_sleep\w*)\b",
    re.IGNORECASE,
)


def check_read_only_sql(sql: str) -> str | None:
    """None αν το SQL φαίνεται ασφαλές, αλλιώς μήνυμα σφάλματος."""
    body = (sql or "").strip()
    if not body:
        return "empty SQL"
    if has_multiple_statements(body):
        return "multiple statements are not allowed"
    code = code_only(body)
    if not _READ_ONLY_START_RE.match(code):
        return "only SELECT queries are allowed"
    m = _FORBIDDEN_RE.search(code)
    if m:
        return f"keyword or function '{m.group(1)}' is not allowed (read-only access)"
    return None


def strip_trailing_semicolons(sql: str) -> str:
    body = (sql or "").strip()
    while body.endswith(";"):
        body = body[:-1].rstrip()
    return body


# =========================================================
# IMDb identifiers (tt... / nm...)
# =========================================================
_IMDB_ID_RE = re.compile(r"\b(?:tt|nm)\d{7,9}\b")


def imdb_ids(text: str) -> set[str]:
    return set(_IMDB_ID_RE.findall(text or ""))


def unverified_ids(final_sql: str, seen_text: str) -> list[str]:
    """IDs που εμφανίζονται στο τελικό SQL αλλά ΠΟΤΕ σε αποτέλεσμα εργαλείου αυτού του run."""
    seen = imdb_ids(seen_text)
    return sorted(i for i in imdb_ids(final_sql) if i not in seen)
