# Autonomous SQL Agent with Semantic Caching

Διπλωματική εργασία: ένα πρόγραμμα που απαντά σε ερωτήσεις στα αγγλικά (π.χ. "Who directed Pulp Fiction?") γράφοντας και τρέχοντας SQL σε μια βάση PostgreSQL με τα δεδομένα του IMDb.

Δύο βασικά σημεία:

1. **Ο agent δεν ξέρει το σχήμα της βάσης.** Το ανακαλύπτει μόνος του, ρωτώντας τη βάση (ποιοι πίνακες υπάρχουν, ποιες στήλες, πώς μοιάζουν τα δεδομένα) και μετά γράφει το τελικό SQL.
2. **Semantic cache.** Αν μια παρόμοια ερώτηση έχει ήδη απαντηθεί, ξαναχρησιμοποιούμε το παλιό SQL για να γλιτώσουμε χρόνο. Μετράμε πόσο βοηθά και αν χαλά την ορθότητα. Σύντομα: η verified cache βοηθά (περισσότερες σωστές, λιγότερα βήματα), η unverified όχι (διαδίδει λάθη).

> Ο κώδικας και το benchmark των 200 ερωτήσεων έχουν αλλάξει σύμφωνα με την αναφορά διορθώσεων (βλ. [Αλλαγές μετά την αναφορά](#αλλαγές-μετά-την-αναφορά-διορθώσεων)). Τα αποτελέσματα γράφονται στον φάκελο `results/` (σύνοψη στο `results/summary.md`, ανάλυση στο `results/report.md`). Τα αποτελέσματα της 9/12 (πριν από τον νέο guard του PR 10) δεν ισχύουν πια· αναφέρονται μόνο για σύγκριση στο `results/report.md`.

## Αποτελέσματα

200 ερωτήσεις, 3 runs ανά ρύθμιση, Qwen2.5 7B, κώδικας μετά το PR 10 (νέος guard). Τιμές: μέσος όρος ± τυπική απόκλιση ανάμεσα στα runs.

| | nocache | cosine verified | BERTScore verified | cosine unverified | BERTScore unverified |
|---|---|---|---|---|---|
| Σωστές (strict) / 200 | 26.0 ± 1.7 | 36.3 ± 2.3 | 39.0 ± 10.8 | 18.0 ± 6.1 | 31.3 ± 6.5 |
| Σωστές (lenient) / 200 | 37.0 ± 2.0 | 51.7 ± 2.1 | 50.3 ± 11.8 | 30.0 ± 7.9 | 43.3 ± 6.1 |
| Μέσος χρόνος ανά ερώτηση (s) | 41.5 ± 1.1 | 37.5 ± 11.3* | 32.0 ± 3.8 | 25.4 ± 3.1 | 26.5 ± 1.9 |
| Μέσα βήματα agent | 10.7 ± 0.1 | 7.2 ± 0.0 | 7.5 ± 0.6 | 5.5 ± 0.5 | 5.7 ± 0.3 |
| SQL με σφάλμα | 53.7 ± 2.5 | 39.0 ± 1.0 | 47.3 ± 2.5 | 34.0 ± 5.3 | 30.3 ± 6.5 |
| Σωστές χωρίς cache, λάθος μετά από λάθος SQL της cache | – | 0 | 0 | 14.0 ± 1.0 | 15.0 ± 1.0 |

\* Ένα run ήταν αργό λόγω του LLM (όχι της cache)· χωρίς αυτό ~31 s.

**Βοηθά η cache;** Ναι, μόνο όταν είναι verified (αποθηκεύεται μόνο SQL που επαληθεύτηκε ως σωστό):

- Η verified cache ανεβάζει τις σωστές απαντήσεις (strict) από 26.0 σε 36.3 (cosine) και 39.0 (BERTScore, με μεγάλη διασπορά), με ~30% λιγότερα βήματα και κανένα διαδοθέν λάθος. Κερδίζουν κυρίως οι παραφράσεις (B), τα αντίθετα ζεύγη (D) και οι σύνθετες ερωτήσεις (E).
- Η unverified cache αποθηκεύει κυρίως λάθος SQL (~78-88%) και τα λάθη περνούν στις επόμενες ερωτήσεις. Με cosine πέφτει κάτω από το χωρίς cache (18.0). Είναι πιο γρήγορη μόνο επειδή ο agent αντιγράφει αντί να ψάχνει.
- Με τον νέο guard η cosine verified είχε 3 Exact ανά run, όλα σωστά· το λάθος Exact της 9/12 (Nolan, average runtime ← average rating) μπλοκάρεται πλέον.
- Τελικό SQL με σταθερά IDs: 66/200 χωρίς cache (73.7 στις 9/12), ~48-51 με verified cache.

Αναλυτικά: [`results/report.md`](results/report.md) (απάντηση στο αν βοηθά η cache, ανά ομάδα, Exact/guard, IDs, σύγκριση με 9/12) και όλοι οι πίνακες στο [`results/summary.md`](results/summary.md).

---

## Πώς δουλεύει

```
Νέα ερώτηση
    │
    ▼
Ψάχνουμε στη cache την πιο παρόμοια παλιά ερώτηση (score 0-1)
    │
    ├─ score ≥ exact          → έλεγχος: ίδιες οντότητες, αριθμοί, συνθήκες, ρόλοι, πεδίο;
    │       ├─ ναι → "Exact": ξαναχρησιμοποιούμε το παλιό SQL (χωρίς LLM)
    │       └─ όχι → "Exact→Similar (guard)": το παλιό SQL δίνεται μόνο ως hint
    ├─ score ≥ similar        → "Similar": το παλιό SQL δίνεται ως υπόδειγμα (hint)
    └─ score < similar        → "Zero-Shot": ο agent ξεκινά από το μηδέν
                │
                ▼
        Agent (Qwen2.5 7B μέσω Ollama)
        ρωτά τη βάση → βλέπει αποτέλεσμα → ρωτά ξανά … → τελικό SQL
        (αν το τελικό SQL έχει tt…/nm… IDs που ο agent δεν βρήκε με
         αναζήτηση τίτλου/ονόματος, απορρίπτεται και ο agent τα ψάχνει)
                │
                ▼
        PostgreSQL εκτελεί το SQL (read-only) → αποτέλεσμα
                │
                ▼
        Στη cache μπαίνει μόνο SQL που: έτρεξε με αποτέλεσμα, ο agent
        ολοκλήρωσε κανονικά, δεν έχει ανεπιβεβαίωτα IDs, και (verified
        cache, προεπιλογή) δίνει τη σωστή απάντηση
```

**Verified και unverified cache (`--cache-policy`).** Ένα SQL μπορεί να τρέξει κανονικά αλλά να δίνει λάθος απάντηση. Αν μπει στη cache, το λάθος περνά και σε επόμενες παρόμοιες ερωτήσεις. Με `--cache-policy verified` (προεπιλογή) στη cache μπαίνει μόνο SQL του οποίου το αποτέλεσμα είναι σωστό (strict) σε σύγκριση με το ground truth. Αντιστοιχεί σε μια cache όπου αποθηκεύονται μόνο επιβεβαιωμένες απαντήσεις. Με `--cache-policy unverified` ο έλεγχος αυτός παραλείπεται, για να φανεί στη διπλωματική πόσα λάθη θα διαδίδονταν χωρίς αυτόν. Ο πίνακας «Λάθος SQL στη cache και επίδραση στις απαντήσεις» στο `results/summary.md` το μετρά.

Συγκρίνουμε **δύο τρόπους** μέτρησης ομοιότητας των ερωτήσεων (`--similarity`):
- **cosine** με embeddings (`all-MiniLM-L6-v2`): γρήγορο, γιατί τα embeddings της cache υπολογίζονται μία φορά.
- **bertscore** (`roberta-large`): πιο βαρύ, γιατί συγκρίνει τη νέα ερώτηση με κάθε παλιά, ζευγάρι-ζευγάρι.

## Τι υπάρχει στο repository

| Αρχείο | Τι είναι |
|---|---|
| `evaluate.py` | Ο agent και το πείραμα. Ένα script για όλες τις ρυθμίσεις: `--mode nocache`, `--similarity cosine\|bertscore`, `--runs N` |
| `summarize.py` | Μέσος όρος ± τυπική απόκλιση όλων των runs ανά ρύθμιση → `results/summary.md` |
| `tune_thresholds.py` | Βαθμονόμηση των ορίων exact/similar στο ξεχωριστό σύνολο `calibration_pairs.json` |
| `run_all.sh` | Όλο το πείραμα: χωρίς cache, cosine, BERTScore (verified), N φορές το καθένα, και σύνοψη. `./run_all.sh unverified`: μόνο unverified· `./run_all.sh all`: και τα τρία |
| `run_extra.sh` | Τα νέα πειράματα: σταθερά παραδείγματα, Llama, δεύτερη βάση (βλ. [Νέα πειράματα](#νέα-πειράματα)) |
| `fixed_examples.json` | Τα 5 σταθερά παραδείγματα (ερώτηση + σωστό SQL) του `--mode fixed` |
| `bird_superhero/` | Η δεύτερη βάση: Superhero από το BIRD Mini-Dev, 52 ερωτήσεις και σωστά SQL (βλ. `bird_superhero/README.md`) |
| `cache_guard.py` | Ο έλεγχος πριν από την επαναχρησιμοποίηση SQL σε Exact Match |
| `correctness.py` | Ο έλεγχος ορθότητας ανά γραμμή (strict και lenient) |
| `sql_utils.py` | Εξαγωγή SQL από την απάντηση του LLM, έλεγχος read-only, εύρεση IDs |
| `benchmark_questions.txt` | Οι 200 ερωτήσεις |
| `ground_truth.json` | Το σωστό SQL κάθε ερώτησης |
| `benchmark_meta.json` | Ομάδα (A-E) κάθε ερώτησης και ποια ερώτηση παραφράζει / αντιστρέφει |
| `calibration_pairs.json` | 250 ζεύγη ερωτήσεων με ετικέτα (90 παραφράσεις, 90 άλλη οντότητα, 40 αντίθετα, 30 άσχετα), **χωρίς** κοινές ερωτήσεις ή οντότητες με το benchmark (ελέγχεται αυτόματα) |
| `tools/build_benchmark.py` | Παράγει τα 4 παραπάνω αρχεία (τα templates και οι οντότητες είναι εκεί) |
| `tools/check_ground_truth.py` | Τρέχει τα 200 ground-truth SQL στη βάση και δείχνει ποια δίνουν κενό ή σφάλμα |
| `sql/create_readonly_role.sql` | Δημιουργεί τον ρόλο `imdb_reader` με δικαίωμα μόνο SELECT |
| `requirements.txt` | Οι εκδόσεις των πακέτων |
| `tests/` | Tests (χωρίς βάση, και με μικρή δοκιμαστική βάση + ψεύτικο LLM) |
| `results/` | Τα CSV και `.meta.json` των runs, οι τελικές cache κάθε run (`results/cache/`), η σύνοψη `summary.md` και η αναφορά `report.md` |

## Πώς το τρέχεις

Χρειάζεσαι: Python 3.10-3.13, PostgreSQL με το [IMDb dataset](https://developer.imdb.com/non-commercial-datasets/) (στο schema `imdb`), και το [Ollama](https://ollama.com) με το μοντέλο `qwen2.5`.

```bash
pip install -r requirements.txt
ollama pull qwen2.5
ollama list                       # σημείωσε το ID (digest) του qwen2.5:latest

# Μία φορά, ως διαχειριστής της βάσης: ρόλος μόνο για ανάγνωση
psql -d imdb -v pw="'ένας_κωδικός'" -f sql/create_readonly_role.sql

export PGUSER=imdb_reader
export PGPASSWORD=ένας_κωδικός
# προαιρετικά: PGDATABASE (imdb), PGHOST (localhost), PGPORT (5432)

python evaluate.py --mode nocache --runs 3            # χωρίς cache (σημείο αναφοράς)
python tune_thresholds.py --similarity cosine         # όρια → thresholds_cosine.json
python tune_thresholds.py --similarity bertscore      # όρια → thresholds_bertscore.json
python evaluate.py --similarity cosine --runs 3       # cache με cosine (verified)
python evaluate.py --similarity bertscore --runs 3    # cache με BERTScore (verified)
python summarize.py                                   # πίνακας με μέσο όρο ± απόκλιση
# ή όλα μαζί (μαζί με τη βαθμονόμηση):  ./run_all.sh
# unverified cache:  python evaluate.py --similarity cosine --cache-policy unverified --runs 3

# Μόνο unverified cache (cosine + BERTScore), αν τα υπόλοιπα έχουν ήδη τρέξει με τον ίδιο κώδικα·
# το summarize.py προσθέτει αυτόματα τις νέες στήλες.
./run_all.sh unverified

# Και τα τρία: χωρίς cache, verified και unverified (cosine + BERTScore), 3 runs το καθένα.
./run_all.sh all
```

Το `evaluate.py` **αρνείται να τρέξει** αν ο χρήστης της βάσης μπορεί να γράψει (π.χ. `postgres`). Για δοκιμές μόνο: `--allow-unsafe-role`.

Χρήσιμες επιλογές:

| Επιλογή | Τι κάνει |
|---|---|
| `--runs N` | N επαναλήψεις, η καθεμία με άδεια cache. Αρχεία `results/<ρύθμιση>_run<k>.csv` |
| `--cache-policy verified` | (προεπιλογή) Στη cache μπαίνει μόνο SQL με σωστό αποτέλεσμα. `unverified`: χωρίς αυτόν τον έλεγχο. Αρχεία `cosine_verified_run1.csv`, `cosine_unverified_run1.csv` κ.λπ. |
| `--exact-policy guarded` | (προεπιλογή) Exact μόνο αν περάσει ο έλεγχος, αλλιώς hint |
| `--exact-policy hint` | Το Exact αντιμετωπίζεται πάντα ως ισχυρό hint (καλείται πάντα το LLM) |
| `--exact-policy reuse` | Η αρχική συμπεριφορά (επαναχρησιμοποίηση χωρίς έλεγχο), για σύγκριση |
| `--thresholds-file αρχείο.json` | Άλλο αρχείο ορίων (προεπιλογή: `thresholds_<similarity>.json`) |
| `--exact-threshold`, `--similar-threshold` | Χειροκίνητα όρια (αντί για το αρχείο) |
| `--expected-model-digest <digest>` | Σταματά αν το μοντέλο του Ollama δεν είναι ακριβώς αυτό |
| `--seed`, `--embedding-revision` | Επιπλέον pinning |
| `--limit 10` | Μόνο οι πρώτες 10 ερωτήσεις (γρήγορος έλεγχος) |
| `--tag όνομα` | Επίθημα στο όνομα της ρύθμισης, π.χ. `cosine_tuned` |

### Νέα πειράματα

Απαντούν στα σχόλια του επιβλέποντα. Χρησιμοποιούν δικά τους αρχεία και δεν αλλάζουν τις υπάρχουσες ρυθμίσεις.

| Εντολή | Τι τρέχει | Τι ερώτημα απαντά |
|---|---|---|
| `./run_extra.sh fixed` | Χωρίς cache, με τα ίδια 5 σωστά παραδείγματα σε κάθε ερώτηση | Βοηθά η cache επειδή βρίσκει *παρόμοια* ερώτηση, ή αρκεί οποιοδήποτε σωστό παράδειγμα; |
| `./run_extra.sh superhero` | Χωρίς cache, στη βάση Superhero του BIRD Mini-Dev, 10 πίνακες και 52 ερωτήσεις (→ `results_superhero/`) | Φταίει το IMDb για το χαμηλό ποσοστό; |
| `./run_extra.sh superhero-cache` | Η Superhero με verified cache, πρώτα cosine και μετά BERTScore | Βοηθά η cache και σε άλλη βάση; |
| `./run_extra.sh superhero-fixed` | Η Superhero χωρίς cache, με 5 δικά της σταθερά παραδείγματα | Ισχύει και εδώ ό,τι έδειξαν τα σταθερά παραδείγματα στο IMDb; |
| `./run_extra.sh superhero-unverified` | Η Superhero με unverified cache, πρώτα cosine και μετά BERTScore | Τι γίνεται αν στη cache μπαίνουν και λάθος SQL; |
| `./run_extra.sh llama` | Llama 3.1 8B χωρίς cache | Φταίει το μοντέλο; |
| `./run_extra.sh llama-cache` | Llama 3.1 8B με cosine verified cache | Βοηθά η cache και σε άλλο μοντέλο; |

Αν ένα πείραμα διακοπεί, η ίδια εντολή συνεχίζει από το πρώτο run που δεν τελείωσε. Γρήγορη δοκιμή: `LIMIT=5 ./run_extra.sh fixed` (→ `results_smoke/`).

```bash
# Μία φορά, ως διαχειριστής της βάσης και όχι ως imdb_reader:
createdb superhero
psql -d superhero -f bird_superhero/superhero.sql
# Μία φορά, ως imdb_reader: και τα 5 παραδείγματα πρέπει να δίνουν αποτέλεσμα
python tools/check_ground_truth.py --examples fixed_examples.json
ollama pull llama3.1:8b
```

Τι να προσεχθεί στην ερμηνεία:

- Τα παραδείγματα δεν έχουν καμία ερώτηση, ταινία ή πρόσωπο κοινό με το benchmark. Είναι όμως γραμμένα στο ύφος του ground truth (π.χ. επιλογή της ταινίας με τις περισσότερες ψήφους), ενώ τα hints της cache είναι SQL που έγραψε ο ίδιος ο agent. Δύο από τα πέντε έχουν ίδιο τύπο με ερωτήσεις του benchmark («Who directed…», «Which actors starred…»).
- Η Superhero είναι έτοιμη βάση με ερωτήσεις και σωστά SQL γραμμένα από άλλους, και πολύ μικρότερη από το IMDb (750 ήρωες). Οι ερωτήσεις δεν είναι ίδιου τύπου με τις δικές μας και συνοδεύονται από το evidence του BIRD, άρα η σύγκριση με το IMDb είναι ενδεικτική. Αναλυτικά στο `bird_superhero/README.md`.
- Τα όρια της cache αφορούν μόνο την ομοιότητα των ερωτήσεων, άρα ισχύουν τα ίδια και με άλλο LLM.

### Βαθμονόμηση των ορίων

```bash
python tune_thresholds.py --similarity cosine        # → thresholds_cosine.json
python tune_thresholds.py --similarity bertscore     # → thresholds_bertscore.json
```

Το `evaluate.py` διαβάζει **αυτόματα** το `thresholds_cosine.json` ή `thresholds_bertscore.json`, ανάλογα με το `--similarity`. Αν το αρχείο λείπει, σταματά και λέει ποια εντολή να τρέξεις. Το `run_all.sh` κάνει τη βαθμονόμηση μόνο του, αν δεν έχει γίνει.

Ένα λάθος Exact δίνει λάθος απάντηση χωρίς LLM, άρα το όριο exact πρέπει να μην αφήνει να περάσει **κανένα** ζεύγος που δεν είναι παράφραση. Μόνο με το score αυτό είναι αδύνατο: τα αντίθετα ζεύγη ("above 7" / "below 7") παίρνουν score ~0.99, πάνω από τις πραγματικές παραφράσεις. Γι' αυτό η βαθμονόμηση γίνεται μαζί με τον έλεγχο του `cache_guard.py`, όπως τρέχει και το `evaluate.py` (προεπιλογή `--exact-policy guarded`). Το exact είναι το μικρότερο όριο όπου (α) κανένα μη-παράφραση ζεύγος δεν περνά score + έλεγχο, και (β) το score μόνο του είναι ήδη πάνω από κάθε ερώτηση με άλλη οντότητα ή άσχετη ερώτηση. Έτσι ο ευρετικός έλεγχος χρειάζεται μόνο για τα αντίθετα. Το script τυπώνει και το όριο χωρίς έλεγχο, για σύγκριση στη διπλωματική. Το όριο similar επιλέγεται με μέγιστο F1 για «ίδιο template» έναντι «άσχετης» ερώτησης. Τα ζεύγη βαθμονόμησης δεν έχουν καμία ερώτηση ή οντότητα κοινή με το benchmark.

Τα βαθμονομημένα όρια ισχύουν για `--exact-policy guarded` (και `hint`). Για `--exact-policy reuse` το `evaluate.py` ζητά το `thresholds_<similarity>_reuse.json` (`python tune_thresholds.py --similarity cosine --exact-policy reuse`).

### Αναπαραγωγιμότητα

Κάθε run γράφει δίπλα στο CSV ένα `.meta.json` με: digest του μοντέλου Ollama, seed, όρια, πολιτική, εκδόσεις Python και πακέτων, το μοντέλο ομοιότητας. Η temperature 0 στο Ollama **δεν** είναι πλήρως ντετερμινιστική, γι' αυτό τρέχουμε κάθε ρύθμιση 3-5 φορές και αναφέρουμε μέσο όρο και απόκλιση.

### Tests

```bash
python -m pytest -q                                   # χωρίς βάση
createdb imdb_test                                    # προαιρετικά: με δοκιμαστική βάση
TEST_PGDATABASE=imdb_test PGUSER=postgres python -m pytest -q
```

Τα tests με βάση ελέγχουν ότι και τα 200 ground-truth SQL τρέχουν (σε μικρή συνθετική βάση με το ίδιο σχήμα), ότι ο ρόλος `imdb_reader` δεν μπορεί να γράψει, ότι το `set_config` δεν ξεκλειδώνει εγγραφές, και τη λογική του agent με ψεύτικο LLM.

## Οι 200 ερωτήσεις

| Ομάδα | Ερωτήσεις | Πλήθος | Τι δοκιμάζει | Αναμενόμενο |
|---|---|---|---|---|
| A | 1-30 | 30 | Βασικές ερωτήσεις, 30 διαφορετικά templates | Zero-Shot |
| B | 31-60 | 30 | Η ερώτηση A με άλλα λόγια, ίδια οντότητα (31 ↔ 1, 32 ↔ 2 …) | Exact, ίδιο SQL |
| C | 61-110 | 50 | Ίδιο template με το A, άλλη ταινία/πρόσωπο | Similar (hint), όχι Exact |
| D | 111-140 | 30 | 15 ζεύγη με **αντίθετο** περιορισμό: before/after, above/below, highest/lowest, longest/shortest, first/last, wrote/directed, more/fewer votes | Όχι Exact |
| E | 141-200 | 60 | Σύνθετες ερωτήσεις (πολλά joins, aggregations) | Zero-Shot ή Similar |

Για αλλαγές στις ερωτήσεις: επεξεργασία του `tools/build_benchmark.py` και `python tools/build_benchmark.py`.

## Πώς ελέγχεται η ορθότητα

Το πρόγραμμα τρέχει και το SQL του agent και το σωστό SQL και συγκρίνει τα **αποτελέσματα ανά γραμμή** (η σειρά γραμμών και στηλών δεν μετράει, οι αριθμοί στρογγυλεύονται σε 2 δεκαδικά, τα κείμενα συγκρίνονται χωρίς διάκριση πεζών-κεφαλαίων και **δεν** σπάνε σε κόμματα).

- **strict**: ίδιος αριθμός γραμμών, και κάθε σωστή γραμμή αντιστοιχεί σε μία διαφορετική γραμμή του agent με ακριβώς τις ίδιες τιμές.
- **lenient**: όπως το strict, αλλά ο agent μπορεί να έχει επιπλέον στήλες (π.χ. τίτλο και έτος, όταν ζητήθηκε μόνο ο τίτλος).

Τιμές από διαφορετικές γραμμές δεν μπορούν να «συνδυαστούν» σε ψεύτικο ταίριασμα. `NA` σημαίνει ότι το σωστό SQL δεν έδωσε αποτέλεσμα, και δίνεται ίδια είτε το SQL του agent έτρεξε είτε όχι.

## Τι μετράμε (στήλες του CSV)

| Στήλη | Τι μετράει |
|---|---|
| `Run`, `Question ID`, `Group` | Αριθμός run, ερώτησης και ομάδα (A-E) |
| `Match Type` | `No-Cache`, `Zero-Shot`, `Similar Match`, `Exact Match`, `Exact→Similar (guard)`, `Exact Match (as hint)` |
| `Similarity Score`, `Cached Question` | Το καλύτερο score και η ερώτηση της cache στην οποία αντιστοιχεί |
| `Guard` | `passed`, ή `blocked: …` με τον λόγο (π.χ. `conditions: new=[('time','<')] cached=[('time','>')]`) |
| `T_embed` | Χρόνος για embedding της νέας ερώτησης (μόνο cosine, 0 στο BERTScore) |
| `T_search` | Χρόνος αναζήτησης στη cache (στο BERTScore περιλαμβάνει όλο το κόστος) |
| `T_cache` | `T_embed + T_search` (0 χωρίς cache) |
| `T_llm` | Χρόνος του agent, μαζί με τα ερωτήματα εξερεύνησης στη βάση. 0 στο Exact Match |
| `T_db` | Εκτέλεση του **τελικού** SQL, μία φορά |
| `T_total` | `T_cache + T_llm + T_db`: ο χρόνος που περιμένει ο χρήστης |
| `ReAct Steps` | Πόσους γύρους έκανε ο agent |
| `Hit Step Limit` | Σταμάτησε στο όριο των 15 βημάτων |
| `Repeated-Query Stop` | Σταμάτησε επειδή επαναλάμβανε το ίδιο ερώτημα |
| `Ollama Timeout` | Μια κλήση στο Ollama έληξε ή απέτυχε |
| `ID Rejections` | Πόσες φορές απορρίφθηκε τελικό SQL με IDs που ο agent δεν βρήκε με αναζήτηση τίτλου/ονόματος |
| `Format Retries` | Πόσες φορές ο agent απάντησε με λόγια αντί για SQL και του ζητήθηκε ξανά το SQL |
| `Unverified IDs` | IDs που έμειναν στο τελικό SQL χωρίς να έχουν βρεθεί με αναζήτηση τίτλου/ονόματος |
| `Added To Cache` | Αν το SQL αποθηκεύτηκε στη cache |
| `Cached Entry Correct` | Όταν η ερώτηση πήρε SQL από τη cache (reuse ή hint): αν εκείνη η καταχώριση ήταν σωστή |
| `Rows`, `Status` | Γραμμές αποτελέσματος, `ok` / `empty` / `error` |
| `Correct (strict)`, `Correct (lenient)` | Ορθότητα (βλ. παραπάνω) |

Ο έλεγχος ορθότητας γίνεται **μετά** τη μέτρηση και δεν μετράει σε κανέναν χρόνο.

## Αλλαγές μετά την αναφορά διορθώσεων

| Παρατήρηση | Τι άλλαξε |
|---|---|
| Το όριο Exact δεν ξεχωρίζει παραφράσεις από αντίθετα | `cache_guard.py`: πριν από Exact ελέγχονται οντότητες (με ή χωρίς κεφαλαία), αριθμοί, συνθήκες (before/after, above/below, highest/lowest, …), ρόλοι (wrote/directed, …) και το πεδίο που ζητείται (runtime, rating, votes, year, genre, γέννηση/θάνατος, original title, profession, TV, actress/actor). Αν διαφέρουν, το SQL δίνεται μόνο ως hint. Επιλογή `--exact-policy hint` για «ισχυρό hint». Όρια από βαθμονόμηση σε ξεχωριστό σύνολο (`tune_thresholds.py`) |
| Η cache διαδίδει λάθος SQL | Verified cache (προεπιλογή): στη cache μπαίνει μόνο SQL με σωστό αποτέλεσμα, από κανονική ολοκλήρωση του agent και χωρίς ανεπιβεβαίωτα IDs. Η unverified μένει για σύγκριση και το `summarize.py` μετρά πόσες ερωτήσεις ήταν σωστές χωρίς cache και λάθος μετά από λάθος SQL της cache, χωριστά για Exact και hint. Το hint προειδοποιεί ότι μπορεί να αφορά άλλη οντότητα/συνθήκη και ότι τα IDs πρέπει να ξαναψαχτούν |
| Hard-coded IDs | Ένα tt…/nm… ID στο τελικό SQL γίνεται δεκτό μόνο αν ο agent το βρήκε ψάχνοντας τίτλο ή όνομα (ερώτημα με `WHERE primarytitle/primaryname … = / LIKE '…'` που δεν περιείχε ήδη το ID). Δεν αρκεί να εμφανίστηκε σε οποιοδήποτε αποτέλεσμα: ένα ID που μαντεύτηκε και μετά ψάχτηκε με το ίδιο το ID δεν μετράει. Αλλιώς το SQL απορρίπτεται (έως 2 φορές). Ό,τι μένει καταγράφεται στη στήλη `Unverified IDs`, και το `summarize.py` μετρά πόσα τελικά SQL περιέχουν ακόμα IDs |
| Ένα run, χωρίς διασπορά | `--runs N`, `summarize.py` (μέσος όρος ± απόκλιση), digest μοντέλου και εκδόσεις σε κάθε `.meta.json`, `--expected-model-digest`, `requirements.txt` |
| `check_correct` συγκρίνει σύνολα τιμών | Σύγκριση ανά γραμμή, strict και lenient δίπλα-δίπλα |
| Κόψιμο strings στα κόμματα | Καταργήθηκε |
| "No" αντί για "NA" όταν το SQL του agent αποτυγχάνει | Ίδιος κανόνας NA σε κάθε περίπτωση |
| Κενό στο read-only guard | Κάθε ερώτημα τρέχει σε `BEGIN READ ONLY … ROLLBACK` (το `set_config` δεν μπορεί να το ξεκλειδώσει), ο έλεγχος κειμένου αγνοεί strings/σχόλια και μπλοκάρει data-modifying CTE και `set_config`, και η σύνδεση γίνεται με ρόλο μόνο SELECT (ελέγχεται στην αρχή) |
| Εύθραυστο `extract_sql` | Κόβει στο πρώτο `;` εκτός strings/σχολίων, πιάνει `WITH RECURSIVE` και CTE με λίστα στηλών |
| Το "Hit Step Limit" μπερδεύει 3 αιτίες | Τρεις στήλες: `Hit Step Limit`, `Repeated-Query Stop`, `Ollama Timeout` |
| Δύο διπλά scripts | Ένα `evaluate.py --similarity cosine\|bertscore`. Το `--mode nocache` δεν φορτώνει κανένα μοντέλο ομοιότητας |
| Μικρά θέματα | imports στην αρχή, όχι `idx_has_gt`, `requirements.txt`, pinning |
| Run με και χωρίς cache για σύγκριση | `run_all.sh` τρέχει nocache, cosine και BERTScore (verified) με τον ίδιο αριθμό runs· `run_all.sh unverified` μόνο τις unverified· `run_all.sh all` και τα τρία |
| Benchmark 200 ερωτήσεων | Βλ. [Οι 200 ερωτήσεις](#οι-200-ερωτήσεις) |

## Περιορισμοί

- Ένα μοντέλο (Qwen2.5 7B). Οι επαναλήψεις μετρούν τον θόρυβο του ίδιου μοντέλου, όχι τη γενίκευση σε άλλα.
- Ο έλεγχος του `cache_guard.py` είναι ευρετικός και για αγγλικά. Οι οντότητες βρίσκονται και με πεζά (ό,τι μένει αφού αφαιρεθούν λέξεις λειτουργίας και λεξιλόγιο του τομέα), αλλά αν η μία ερώτηση γράφει έναν τίτλο με κεφαλαία και η άλλη με πεζά, ένας τίτλος από κοινές λέξεις (π.χ. "The Truman Show") μπορεί να μπλοκαριστεί. Όταν αμφιβάλλει, υποβιβάζει σε hint (ασφαλής κατεύθυνση). Στα 250 ζεύγη βαθμονόμησης περνούν και οι 90 παραφράσεις και μπλοκάρονται όλα τα υπόλοιπα (και με πεζά)· στο benchmark περνούν ακριβώς τα 30 ζεύγη παραφράσεων της ομάδας B. Το λεξιλόγιο φτιάχτηκε κοιτώντας αυτά τα ζεύγη, άρα δεν είναι ανεξάρτητη μέτρηση.
- Η verified cache χρησιμοποιεί το ground truth για να αποφασίσει τι θα αποθηκευτεί. Σε πραγματική χρήση αυτό θα ήταν επιβεβαίωση από χρήστη. Δείχνει το όφελος μιας cache χωρίς λάθη· η unverified δείχνει τη χειρότερη περίπτωση.
- Το Ollama τρέχει στον ίδιο υπολογιστή με τα υπόλοιπα, οπότε οι χρόνοι έχουν διακυμάνσεις (π.χ. το run 2 της cosine verified ήταν αργό λόγω του LLM).
- Οι ερωτήσεις τρέχουν πάντα με την ίδια σειρά (A→E). Η cache γεμίζει πρώτα από τις βασικές ερωτήσεις και οι B-E είναι παραλλαγές τους, άρα σε πραγματική χρήση το κέρδος μπορεί να είναι μικρότερο.
- Με verified cache το αποτέλεσμα εξαρτάται από το πόσες σωστές απαντήσεις δόθηκαν νωρίς (περισσότερες καταχωρίσεις → περισσότερα hints). Γι' αυτό η BERTScore verified έχει μεγάλη διασπορά (30 / 36 / 51 σωστές) και με 3 runs η σύγκριση cosine–BERTScore δεν είναι αξιόπιστη.
- Το BERTScore δεν έχει Exact Match: ζεύγη που διαφέρουν μόνο στο έτος παίρνουν score ~0.98, οπότε η βαθμονόμηση έδωσε όριο exact 1.0.
- Το BERTScore χρησιμοποιεί μεγαλύτερο μοντέλο (`roberta-large`) από το cosine (`MiniLM`), οπότε η σύγκριση ταχύτητας δεν είναι ίδιου μεγέθους μοντέλου.
- Τα ground-truth SQL των 200 ερωτήσεων ελέγχθηκαν στα πραγματικά δεδομένα του IMDb με το `tools/check_ground_truth.py` (όλα δίνουν αποτέλεσμα).
