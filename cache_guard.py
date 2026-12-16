"""Έλεγχος πριν από την επαναχρησιμοποίηση SQL της cache σε Exact Match.

Το score ομοιότητας (cosine ή BERTScore) δεν ξεχωρίζει παραφράσεις από ερωτήσεις με
αντίθετο νόημα: με cosine το "before 2010" παίρνει ~0.99 απέναντι στο
"after 2010", πάνω από κάθε πραγματική παράφραση. Γι' αυτό ένα υψηλό score δεν αρκεί.

Εδώ βγάζουμε από κάθε ερώτηση μια «υπογραφή» με:
  - entities   : ονόματα/τίτλους, ανεξάρτητα από κεφαλαία/πεζά: όλες οι λέξεις περιεχομένου που
                 μένουν αφού αφαιρεθούν οι λέξεις λειτουργίας (who, the, of ...), το λεξιλόγιο του
                 τομέα (movie, film, imdb ...) και οι λέξεις που ήδη καλύπτουν οι υπόλοιπες ομάδες.
                 Επιπλέον κρατάμε και τις λέξεις με κεφαλαίο αρχικό μέσα στην πρόταση, ώστε ένας
                 τίτλος όπως "Up" ή "Her" να μη χάνεται επειδή είναι και κοινή λέξη.
  - numbers    : αριθμούς (έτη, όρια, πλήθη), και αριθμούς γραμμένους ολογράφως
  - conditions : κατεύθυνση συγκρίσεων και υπερθετικών (before/after, above/below,
                 highest/lowest, longest/shortest, first/last ...), είδος aggregation
                 (count / average / sum) και άρνηση (not / without / except ...)
  - roles      : ρόλους (directed/wrote/acted/produced/composed ...)
  - attributes : το πεδίο που ζητά η ερώτηση (runtime, rating, votes, year, genre, birth/death,
                 original title, profession, TV). Έτσι το "average runtime" δεν ξαναχρησιμοποιεί
                 το SQL του "average rating" (Q179).

Το SQL της cache ξαναχρησιμοποιείται αυτούσιο ΜΟΝΟ αν οι δύο υπογραφές είναι ίδιες.
Αλλιώς η ερώτηση υποβιβάζεται σε Similar Match (το SQL δίνεται απλώς ως hint).

Είναι ευρετικός κανόνας για αγγλικές ερωτήσεις. Λειτουργεί ως φίλτρο ασφαλείας και όχι ως
εγγύηση: όταν αμφιβάλλει μπλοκάρει, οπότε η ερώτηση απλώς πηγαίνει στον agent με hint.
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

# Το πεδίο που ζητά η ερώτηση. Ένα έτος (π.χ. 2010) μέσα στην ερώτηση μετράει επίσης ως "year".
_ATTRIBUTE_PATTERNS = [
    (r"\b(?:runtime|run\s?time|running\s+time|how\s+long|length|lengths|duration|minutes?|mins?|"
     r"longest|shortest|lasts?|lasted|lasting)\b", "runtime"),
    (r"\b(?:rating|ratings|rated|rate|rates)\b", "rating"),
    (r"\b(?:vote|votes|voted|voting)\b", "votes"),
    (r"\b(?:year|years|when|(?:1[89]|20)\d\d)\b", "year"),
    (r"\b(?:genres?|categor(?:y|ies))\b", "genre"),
    (r"\b(?:born|birth\w*)\b", "birth"),
    (r"\b(?:die|died|dies|death|dead|pass(?:ed)?\s+away)\b", "death"),
    (r"\b(?:original(?:ly)?\s+(?:title|name|called)|originally)\b", "original_title"),
    (r"\b(?:professions?|professionally|occupations?|jobs?)\b", "profession"),
    (r"\b(?:tv|television|series|mini-?series|sitcom|episodes?)\b", "tv"),
    (r"\b(?:actress\w*|wom[ae]n|females?)\b", "female"),
    (r"\b(?:m[ae]n|males?)\b", "male"),
]
_ATTRIBUTE_RES = [(re.compile(p, re.IGNORECASE), a) for p, a in _ATTRIBUTE_PATTERNS]

# Λέξεις που δεν είναι οντότητες: λέξεις λειτουργίας, ερωτηματικά, ρήματα «γεμίσματος»
# και λεξιλόγιο του τομέα. Ό,τι μένει (με πεζά) θεωρείται μέρος ονόματος ή τίτλου.
_STOPWORDS = set("""
a an the of in on at to for from by with as and or but both either neither all any each every some
who whom whose what which when where why how whats is are was were be been being am do does did done
has have had having will would can could shall should may might must
i me my we us our you your he him his she her it its they them their this that these those there here
please tell give show list name names named find return get let know known
movie movies film films picture pictures feature title titles imdb
people person persons member members credited credit credits listed list cast crew
one ones number numbers total count
also only just ever such than then so very much many more most
into out up about over under during through via per among within according
belong belongs belonged involved involve work works worked working make made making
received receive receives get gets got
come came comes release released releases releasing
main primary principal kind kinds type types sort classified considered created users user
""".split())

_TOKEN_STRIP = "()[]{}?!,;:\"“”«»"


def _clean(tok: str) -> str:
    tok = tok.strip(_TOKEN_STRIP)
    if tok.endswith(".") and not re.fullmatch(r"[A-Z]\.", tok):  # κράτα αρχικά όπως "L."
        tok = tok.rstrip(".")
    return tok.strip(_TOKEN_STRIP)


def _is_cap(tok: str) -> bool:
    return bool(tok) and tok[0].isupper()


def entity_spans(question: str) -> set[str]:
    """Ολόκληρα ονόματα/τίτλοι: ακολουθίες λέξεων με κεφαλαίο αρχικό (π.χ. "christopher nolan").

    Χρησιμοποιείται ως συμπλήρωμα στην extract_entities και στον έλεγχο ότι το σύνολο βαθμονόμησης
    δεν έχει κοινές οντότητες με το benchmark.
    """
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


def _strip_covered(question: str) -> str:
    """Σβήνει ό,τι καλύπτουν ήδη οι συνθήκες, οι ρόλοι, τα πεδία και οι αριθμοί."""
    text = _normalize(question)
    for rx, _g, _v in _CONDITION_RES:
        text = rx.sub(" ", text)
    for rx, _r in _ROLE_RES:
        text = rx.sub(" ", text)
    for rx, _a in _ATTRIBUTE_RES:
        text = rx.sub(" ", text)
    return re.sub(r"\d[\d,]*(?:\.\d+)?", " ", text)


def _content_words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)*", text.lower()):
        w = re.sub(r"['’]s$", "", w)          # "Spielberg's" -> "spielberg"
        if w and w not in _STOPWORDS and w not in _NUMBER_WORDS:
            out.add(w)
    return out


def extract_entities(question: str) -> set[str]:
    """Λέξεις ονομάτων/τίτλων, με πεζά, ανεξάρτητα από το αν γράφτηκαν με κεφαλαίο.

    = λέξεις περιεχομένου που περισσεύουν (βλ. _STOPWORDS) ∪ λέξεις των ακολουθιών με κεφαλαίο.
    Συγκρίνονται ως σύνολο λέξεων, οπότε "pulp fiction" και "Pulp Fiction" δίνουν το ίδιο.
    """
    words = _content_words(_strip_covered(question))
    for span in entity_spans(question):
        words |= {re.sub(r"['’]s$", "", w) for w in span.split()} - _ARTICLES - _CONNECTORS
    return words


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


_ATTR_WORDS = r"(?:votes?|ratings?|year|runtime|popularity)"
_SYNONYMS = [
    (r"\bwr[oi]te the (?:film |movie |musical |original )?score\b", "composed the music"),
    (r"\b(?:film|movie|musical|original) score\b", "music"),
    (r"\bthe score (for|of|in)\b", r"the music \1"),
    (r"\bscore\b", "rating"),                                   # "IMDb score" = rating
    (r"\bdirector of photography\b", "cinematographer"),
    (r"\bwho shot\b", "who was the cinematographer of"),
    (r"\bhow many minutes\b", "what runtime"),
    (r"\blast\s*(?=\?|$)", "runtime"),                           # "... does X last?"
    (r"\b(?:highest|largest|greatest|biggest) number of\b", "most"),
    (r"\b(?:lowest|smallest) number of\b", "fewest"),
    (r"\b(?:most )?popular\b", "most voted"),
    (r"\bpremiered?\b", "released"),
    (r"\b(?:actors? and actress(?:es)?|actress(?:es)? and actors?)\b", "actors"),   # όλο το cast
    (r"\b(films?|movies?) by\b(?!\s+(?:the\s+)?" + _ATTR_WORDS + r")", r"\1 directed by"),
]


def _normalize(question: str) -> str:
    """Ενοποιεί ισοδύναμες διατυπώσεις πριν από την εξαγωγή συνθηκών και ρόλων."""
    q = re.sub(r"\bfrom\s+(\d{4})\s+(?:until|till|to|through|thru)\s+(\d{4})\b", r"between \1 and \2",
               question, flags=re.IGNORECASE)
    q = re.sub(r"\bfeature\s+(films?|movies?)\b", r"\1", q, flags=re.IGNORECASE)  # "feature film" != "featuring"
    # Συνώνυμα που αλλιώς θα έμοιαζαν με άλλο ρόλο/πεδίο/συνθήκη.
    for pat, rep in _SYNONYMS:
        q = re.sub(pat, rep, q, flags=re.IGNORECASE)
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


def extract_attributes(question: str) -> set[str]:
    q = _normalize(question)
    return {attr for rx, attr in _ATTRIBUTE_RES if rx.search(q)}


def signature(question: str) -> dict:
    return {
        "entities": extract_entities(question),
        "numbers": extract_numbers(question),
        "conditions": extract_conditions(question),
        "roles": extract_roles(question),
        "attributes": extract_attributes(question),
    }


def compare(new_question: str, cached_question: str) -> list[str]:
    """Λίστα διαφορών (κενή = ασφαλές να ξαναχρησιμοποιηθεί το SQL)."""
    a, b = signature(new_question), signature(cached_question)
    reasons = []
    for key in ("entities", "numbers", "conditions", "roles", "attributes"):
        if a[key] != b[key]:
            only_new = sorted(map(str, a[key] - b[key]))
            only_old = sorted(map(str, b[key] - a[key]))
            reasons.append(f"{key}: new={only_new} cached={only_old}")
    return reasons
