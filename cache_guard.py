"""Έλεγχος πριν από την επαναχρησιμοποίηση SQL της cache σε Exact Match.

Το score ομοιότητας (cosine ή BERTScore) δεν ξεχωρίζει παραφράσεις από ερωτήσεις με
αντίθετο νόημα: στο προκαταρκτικό πείραμα το "before 2010" πήρε 0.994 απέναντι στο
"after 2010", πάνω από κάθε πραγματική παράφραση. Γι' αυτό ένα υψηλό score δεν αρκεί.

Εδώ βγάζουμε από κάθε ερώτηση μια «υπογραφή» με:
  - entities   : ονόματα/τίτλους (ακολουθίες λέξεων με κεφαλαίο αρχικό)
  - numbers    : αριθμούς (έτη, όρια, πλήθη), και αριθμούς γραμμένους ολογράφως
  - conditions : κατεύθυνση συγκρίσεων και υπερθετικών (before/after, above/below,
                 highest/lowest, longest/shortest, first/last ...), είδος aggregation
                 (count / average / sum) και άρνηση (not / without / except ...)
  - roles      : ρόλους (directed/wrote/acted/produced/composed ...)

Το SQL της cache ξαναχρησιμοποιείται αυτούσιο ΜΟΝΟ αν οι δύο υπογραφές είναι ίδιες.
Αλλιώς η ερώτηση υποβιβάζεται σε Similar Match (το SQL δίνεται απλώς ως hint).

Είναι ευρετικός κανόνας για αγγλικές ερωτήσεις: ένας τίτλος γραμμένος με πεζά δεν
αναγνωρίζεται ως entity. Γι' αυτό λειτουργεί ως φίλτρο ασφαλείας και όχι ως εγγύηση.
"""
from __future__ import annotations

import re

# Λέξεις με κεφαλαίο που ΔΕΝ είναι οντότητες (ερωτηματικά, ρήματα εντολής, ακρωνύμια)
_STOP_CAPS = {
    "who", "what", "which", "when", "where", "how", "why", "whose", "list", "show", "give", "tell", "name",
    "can", "could", "would", "count", "in", "under", "with", "is", "are", "was", "were", "did", "does", "do",
    "imdb", "tv", "i", "please", "find", "return", "get", "for", "from", "of", "on", "at", "between", "and",
}
_CONNECTORS = {"of", "the", "and", "a", "an", "in", "on", "to", "for", "de", "del", "la", "le", "von", "van", "da", "di", "du"}
_ARTICLES = {"the", "a", "an"}

_NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10", "twenty": "20", "hundred": "100", "thousand": "1000",
    "million": "1000000",
}

# (κανονική έκφραση, ομάδα, τιμή). Η σειρά μετράει: οι φράσεις πολλών λέξεων πρώτα,
# και κάθε ταίριασμα «σβήνεται» ώστε π.χ. το "most recent" να μη μετρήσει και ως "most".
_NUM_AHEAD = r"(?=\s+(?:a\s+|an\s+|the\s+year\s+)?[\d.]+)"
_CONDITION_PATTERNS = [
    (r"\bmost recent\b", "order", "last"),
    (r"\bat least\b", "cmp", ">="),
    (r"\bat most\b", "cmp", "<="),
    (r"\bno (?:more|later) than\b", "cmp", "<="),
    (r"\bno (?:less|fewer|earlier) than\b", "cmp", ">="),
    (r"\b(?:more|greater|higher|larger|bigger) than\b", "cmp", ">"),
    (r"\b(?:less|fewer|lower|smaller) than\b", "cmp", "<"),
    (r"\b(?:earlier than|prior to)\b", "time", "<"),
    (r"\blater than\b", "time", ">"),
    (r"\b(?:before|until|till)\b" + _NUM_AHEAD, "time", "<"),
    (r"\b(?:after|since)\b" + _NUM_AHEAD, "time", ">"),
    (r"\b(?:above|over|exceeding|beyond)\b" + _NUM_AHEAD, "cmp", ">"),
    (r"\b(?:below|under)\b" + _NUM_AHEAD, "cmp", "<"),
    (r"\b(?:highest|best|top|greatest|most|maximum|max)\b", "extreme", "max"),
    (r"\b(?:lowest|worst|bottom|least|fewest|minimum|min)\b", "extreme", "min"),
    (r"\blongest\b", "length", "max"),
    (r"\bshortest\b", "length", "min"),
    (r"\b(?:first|earliest|oldest)\b", "order", "first"),
    (r"\b(?:last|latest|newest)\b", "order", "last"),
    (r"\b(?:sum of|total)\b(?!\s+number)", "agg", "sum"),
    (r"\b(?:how many|number of|count of|count)\b", "agg", "count"),
    (r"\b(?:average|mean)\b", "agg", "avg"),
    (r"\b(?:not|never|without|except|excluding|n't)\b", "neg", "not"),
]
_CONDITION_RES = [(re.compile(p, re.IGNORECASE), g, v) for p, g, v in _CONDITION_PATTERNS]

_ROLE_PATTERNS = [
    (r"\b(?:direct\w*|filmmaker)\b", "director"),
    (r"\b(?:wr[oi]te|writ\w*|written|screenwriter\w*|screenplay\w*)\b", "writer"),
    (r"\b(?:act|acts|acted|acting|actor\w*|actress\w*|star|stars|starred|starring|play|plays|played|"
     r"appear\w*|cast|feature|features|featured|featuring)\b", "actor"),
    (r"\b(?:produc\w*)\b", "producer"),
    (r"\b(?:compos\w*|music|soundtrack)\b", "composer"),
    (r"\b(?:cinematograph\w*)\b", "cinematographer"),
    (r"\b(?:edit\w*)\b", "editor"),
]
_ROLE_RES = [(re.compile(p, re.IGNORECASE), r) for p, r in _ROLE_PATTERNS]

_TOKEN_STRIP = "()[]{}?!,;:\"“”«»"


def _clean(tok: str) -> str:
    tok = tok.strip(_TOKEN_STRIP)
    if tok.endswith(".") and not re.fullmatch(r"[A-Z]\.", tok):  # κράτα αρχικά όπως "L."
        tok = tok.rstrip(".")
    return tok.strip(_TOKEN_STRIP)


def _is_cap(tok: str) -> bool:
    return bool(tok) and tok[0].isupper()


def extract_entities(question: str) -> set[str]:
    raw = question.split()
    toks = [_clean(t) for t in raw]
    spans, cur = [], []
    for i, tok in enumerate(toks):
        if not tok:
            continue
        low = tok.lower()
        if _is_cap(tok) and not (not cur and low in _STOP_CAPS):
            cur.append(tok)
        elif cur and low in _CONNECTORS and i + 1 < len(toks) and _is_cap(toks[i + 1]):
            cur.append(tok)
        else:
            if cur:
                spans.append(cur)
            cur = []
    if cur:
        spans.append(cur)
    out = set()
    for span in spans:
        words = [w.lower() for w in span]
        while words and words[0] in _ARTICLES:
            words = words[1:]
        while words and words[-1] in _CONNECTORS:
            words = words[:-1]
        if words:
            out.add(" ".join(words))
    return out


def extract_numbers(question: str) -> set[str]:
    nums = set()
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", question):
        s = m.group(0).replace(",", "")
        try:
            f = float(s)
        except ValueError:
            continue
        nums.add(str(int(f)) if f.is_integer() else str(f))
    for w in re.findall(r"[A-Za-z]+", question.lower()):
        if w in _NUMBER_WORDS:
            nums.add(_NUMBER_WORDS[w])
    return nums


def _normalize(question: str) -> str:
    """Ενοποιεί ισοδύναμες διατυπώσεις πριν από την εξαγωγή συνθηκών και ρόλων."""
    q = re.sub(r"\bfrom\s+(\d{4})\s+(?:until|till|to|through|thru)\s+(\d{4})\b", r"between \1 and \2",
               question, flags=re.IGNORECASE)
    q = re.sub(r"\bfeature\s+(films?|movies?)\b", r"\1", q, flags=re.IGNORECASE)  # "feature film" != "featuring"
    return q


def extract_conditions(question: str) -> set[tuple[str, str]]:
    text = _normalize(question)
    found = set()
    for rx, group, value in _CONDITION_RES:
        if rx.search(text):
            found.add((group, value))
            text = rx.sub(" ", text)
    return found


def extract_roles(question: str) -> set[str]:
    q = _normalize(question)
    return {role for rx, role in _ROLE_RES if rx.search(q)}


def signature(question: str) -> dict:
    return {
        "entities": extract_entities(question),
        "numbers": extract_numbers(question),
        "conditions": extract_conditions(question),
        "roles": extract_roles(question),
    }


def compare(new_question: str, cached_question: str) -> list[str]:
    """Λίστα διαφορών (κενή = ασφαλές να ξαναχρησιμοποιηθεί το SQL)."""
    a, b = signature(new_question), signature(cached_question)
    reasons = []
    for key in ("entities", "numbers", "conditions", "roles"):
        if a[key] != b[key]:
            only_new = sorted(map(str, a[key] - b[key]))
            only_old = sorted(map(str, b[key] - a[key]))
            reasons.append(f"{key}: new={only_new} cached={only_old}")
    return reasons
