# Superhero (BIRD Mini-Dev)

Η δεύτερη βάση των πειραμάτων, ως proof of concept: πόσο από το χαμηλό ποσοστό οφείλεται στο IMDb;

| Αρχείο | Τι είναι |
|---|---|
| `superhero.sql` | Οι 10 πίνακες της Superhero (750 ήρωες, 5.825 εγγραφές δυνάμεων) για PostgreSQL |
| `questions.txt` | Οι 52 ερωτήσεις, η καθεμία μαζί με το evidence του BIRD |
| `ground_truth.json` | Το σωστό SQL του BIRD για κάθε ερώτηση |
| `meta.json` | Δυσκολία κατά BIRD (14 simple, 26 moderate, 12 challenging) και αρχικός αριθμός ερώτησης |

## Πηγή και άδεια

[BIRD Mini-Dev](https://github.com/bird-bench/mini_dev), Li et al., *Can LLM Already Serve as a Database Interface? A BIg Bench for Large-Scale Database Grounded Text-to-SQLs*, NeurIPS 2023. Άδεια [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), που ισχύει και για τα αρχεία αυτού του φακέλου.

- Ερωτήσεις: [έκδοση 2025-07-04](https://huggingface.co/datasets/birdsql/bird_mini_dev/tree/main/archive/bird_mini_dev_2025-07-04).
- Δεδομένα: `MINIDEV_postgresql/BIRD_dev.sql`. Το αρχείο αυτό έχει μαζί και τις 11 βάσεις του BIRD.

Τι αλλάξαμε: κρατήσαμε μόνο τους πίνακες της Superhero, βάλαμε το evidence στην ίδια γραμμή με την ερώτηση, και προσθέσαμε δικαίωμα SELECT για τον `imdb_reader`. Ερωτήσεις, σωστά SQL και δεδομένα είναι όπως τα δίνει το BIRD (`tools/build_bird_superhero.py`).

## Αποφάσεις

- **Έκδοση 2025 και όχι 2026.** Στην ανανεωμένη έκδοση του Οκτωβρίου 2026 η Superhero έχει 50 ερωτήσεις, από τις οποίες 47 είναι challenging. Εδώ χρειαζόμαστε κάτι απλό. Το BIRD χαρακτηρίζει πλέον την έκδοση 2025 ιστορική, και διόρθωσε λάθη της στη νεότερη.
- **Με evidence.** Είναι μια σύντομη εξήγηση ανά ερώτηση, π.χ. «superpowers refers to power_name». Τη δίνουμε γιατί έτσι έχουν μετρηθεί και τα μοντέλα του BIRD. Στο IMDb ο agent δεν παίρνει τέτοια βοήθεια.
- **Ίδιος έλεγχος ορθότητας** με το IMDb (strict και lenient, `correctness.py`), όχι το EX του BIRD.

## Σημείο αναφοράς

Οι απαντήσεις που έχει δημοσιεύσει το BIRD (PostgreSQL, με evidence), στις ίδιες 52 ερωτήσεις, με τον δικό μας έλεγχο:

| Μοντέλο | Strict / 52 | Lenient / 52 |
|---|---|---|
| gpt-4 | 38 (73%) | 41 |
| llama3-70b-instruct | 34 (65%) | 34 |
| gpt-35-turbo | 31 (60%) | 32 |
| llama3-8b-instruct | 26 (50%) | 27 |

Η Superhero είναι ευκολότερη από το σύνολο του Mini-Dev, όπου το BIRD δίνει 35,8% στο gpt-4 και 18,4% στο llama3-8b-instruct (EX, PostgreSQL). Τα μοντέλα αυτά είχαν το σχήμα της βάσης έτοιμο στο prompt, ενώ ο δικός μας agent το ανακαλύπτει μόνος του.

## Περιορισμοί

- Σε 4 ερωτήσεις το σωστό SQL διαλέγει αυθαίρετα ανάμεσα σε ισοδύναμες απαντήσεις, άρα μια σωστή απάντηση μπορεί να μετρηθεί λάθος: 10 (3 ισόβαθμοι), 20 (οποιεσδήποτε 5 δυνάμεις), 27 (63 ισόβαθμοι), 41 (40 ισόβαθμοι).
- Κάποια evidence και σωστά SQL έχουν λάθη του BIRD, π.χ. η 46 μπερδεύει το male με το female στο evidence. Δεν τα διορθώσαμε.
- Οι ερωτήσεις είναι δημόσιες από το 2023, άρα τα μοντέλα μπορεί να τις έχουν δει στην εκπαίδευσή τους.
