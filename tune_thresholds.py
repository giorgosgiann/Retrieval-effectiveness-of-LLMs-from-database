"""Βαθμονόμηση των ορίων Exact / Similar σε ΞΕΧΩΡΙΣΤΟ σύνολο ερωτήσεων (calibration_pairs.json).

Το σύνολο βαθμονόμησης δεν έχει καμία ερώτηση ή οντότητα κοινή με το benchmark, άρα τα όρια
δεν «βλέπουν» τα δεδομένα στα οποία αξιολογούνται. Ετικέτες ζευγών:
  same              παράφραση, ίδια οντότητα           -> το SQL μπορεί να ξαναχρησιμοποιηθεί (Exact)
  different_entity  ίδιο template, άλλη οντότητα       -> χρήσιμο μόνο ως hint (Similar)
  opposite          ίδια διατύπωση, αντίθετη συνθήκη   -> χρήσιμο μόνο ως hint (Similar)
  unrelated         άλλο template                      -> Zero-Shot

Επιλογή ορίου exact (ένα λάθος Exact δίνει λάθος απάντηση χωρίς LLM, άρα θέλουμε precision = 1):
  --exact-policy guarded (προεπιλογή, όπως στο evaluate.py): ένα ζεύγος «περνά» αν score >= όριο
            ΚΑΙ περνά τον έλεγχο του cache_guard.py. Το score μόνο του δεν ξεχωρίζει τα αντίθετα
            (before/after έχουν score ~0.99), αυτό το κάνει ο έλεγχος. Το όριο επιλέγεται ως το
            μικρότερο όπου (α) κανένα μη-'same' ζεύγος δεν περνά, και (β) το score ΜΟΝΟ ΤΟΥ είναι
            πάνω από κάθε ζεύγος 'different_entity' / 'unrelated', ώστε ο ευρετικός έλεγχος να
            χρειάζεται μόνο για τα αντίθετα και όχι για να ξεχωρίσει άλλες οντότητες.
  --exact-policy reuse: χωρίς έλεγχο, μόνο με το score (όπως στο αρχικό πείραμα). Συνήθως ΔΕΝ
            υπάρχει όριο με precision = 1, γιατί τα αντίθετα έχουν score πάνω από τις παραφράσεις.
            Τότε επιλέγεται το μέγιστο F1 και τυπώνεται προειδοποίηση.
  similar = το όριο με το μέγιστο F1 για «ίδιο template» (same/different_entity/opposite) έναντι unrelated.

    python tune_thresholds.py --similarity cosine     -> thresholds_cosine.json  (για --exact-policy guarded)
    python tune_thresholds.py --similarity bertscore  -> thresholds_bertscore.json
    python evaluate.py --similarity cosine --thresholds-file thresholds_cosine.json --tag tuned
"""
from __future__ import annotations

import argparse
import json

import cache_guard


def scores_cosine(pairs, model_name: str, revision: str | None):
    from sentence_transformers import SentenceTransformer, util
    model = SentenceTransformer(model_name, revision=revision)
    a = model.encode([p["q1"] for p in pairs], convert_to_tensor=True, normalize_embeddings=True)
    b = model.encode([p["q2"] for p in pairs], convert_to_tensor=True, normalize_embeddings=True)
    return [float(util.cos_sim(a[i], b[i])) for i in range(len(pairs))]


def scores_bertscore(pairs, lang: str = "en", rescale: bool = True):
    from bert_score import BERTScorer
    scorer = BERTScorer(lang=lang, rescale_with_baseline=rescale)
    _, _, f1 = scorer.score([p["q2"] for p in pairs], [p["q1"] for p in pairs])
    return [float(x) for x in f1]


def prf(scores, positives, t):
    tp = sum(1 for s, y in zip(scores, positives) if s >= t and y)
    fp = sum(1 for s, y in zip(scores, positives) if s >= t and not y)
    fn = sum(1 for s, y in zip(scores, positives) if s < t and y)
    prec = tp / (tp + fp) if tp + fp else 1.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return prec, rec, f1, fp


def candidates(scores):
    return sorted(set(round(s, 4) for s in scores) | {1.0})


def choose_exact_guarded(scores, labels, guard_ok):
    """Μικρότερο όριο με precision=1 (score + έλεγχος) και score πάνω από κάθε άλλη οντότητα/άσχετη ερώτηση."""
    floor = max((s for s, lab in zip(scores, labels) if lab in ("different_entity", "unrelated")), default=0.0)
    for t in candidates(scores):
        if t <= floor:
            continue
        passed = [s >= t and ok for s, ok in zip(scores, guard_ok)]
        if all(lab == "same" for p, lab in zip(passed, labels) if p) and any(passed):
            return t, (f"precision=1 με τον έλεγχο, και πάνω από το μέγιστο score άλλης οντότητας/άσχετης "
                       f"ερώτησης ({floor:.3f})")
    return 1.0, "ΠΡΟΣΟΧΗ: κανένα όριο δεν πληροί τα κριτήρια, Exact ουσιαστικά απενεργοποιείται"


def guarded_stats(scores, labels, guard_ok, t):
    passed = [s >= t and ok for s, ok in zip(scores, guard_ok)]
    tp = sum(p and lab == "same" for p, lab in zip(passed, labels))
    fp = sum(p and lab != "same" for p, lab in zip(passed, labels))
    n_same = sum(lab == "same" for lab in labels)
    return (tp / (tp + fp) if tp + fp else 1.0), (tp / n_same if n_same else 0.0), fp


def choose_exact(scores, labels):
    pos = [lab == "same" for lab in labels]
    max_neg = max((s for s, y in zip(scores, pos) if not y), default=0.0)
    safe = [t for t in candidates(scores) if t > max_neg]
    t_safe = min(safe) if safe else None
    best_f1 = max(candidates(scores), key=lambda t: prf(scores, pos, t)[2])
    if t_safe is not None and t_safe < 1.0 and prf(scores, pos, t_safe)[1] > 0:
        return t_safe, "precision=1 (κανένα μη-παράφραση ζεύγος δεν περνά)"
    return best_f1, "ΠΡΟΣΟΧΗ: δεν υπάρχει όριο με precision=1 και recall>0, επιλέχθηκε το μέγιστο F1"


def choose_similar(scores, labels):
    pos = [lab != "unrelated" for lab in labels]
    return max(candidates(scores), key=lambda t: prf(scores, pos, t)[2])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--similarity", choices=["cosine", "bertscore"], default="cosine")
    p.add_argument("--pairs", default="calibration_pairs.json")
    p.add_argument("--embedding-model", default="all-MiniLM-L6-v2")
    p.add_argument("--embedding-revision", default=None)
    p.add_argument("--exact-policy", choices=["guarded", "reuse"], default="guarded",
                   help="guarded: όπως η προεπιλογή του evaluate.py (score + έλεγχος). reuse: μόνο score.")
    p.add_argument("--out", default=None)
    args = p.parse_args()

    with open(args.pairs, encoding="utf-8") as f:
        pairs = json.load(f)
    labels = [pr["label"] for pr in pairs]
    scores = (scores_cosine(pairs, args.embedding_model, args.embedding_revision)
              if args.similarity == "cosine" else scores_bertscore(pairs))

    print(f"{'label':<17} {'n':>3} {'min':>6} {'mean':>6} {'max':>6}")
    for lab in ["same", "different_entity", "opposite", "unrelated"]:
        s = [x for x, y in zip(scores, labels) if y == lab]
        if s:
            print(f"{lab:<17} {len(s):>3} {min(s):>6.3f} {sum(s) / len(s):>6.3f} {max(s):>6.3f}")

    guard_ok = [not cache_guard.compare(pr["q2"], pr["q1"]) for pr in pairs]
    t_reuse, why_reuse = choose_exact(scores, labels)
    t_guard, why_guard = choose_exact_guarded(scores, labels, guard_ok)

    pe, re_, f1e, fpe = prf(scores, [lab == "same" for lab in labels], t_reuse)
    print(f"\nΧωρίς έλεγχο (reuse):  exact = {t_reuse:.4f}  ({why_reuse})\n"
          f"    precision={pe:.2f} recall={re_:.2f} F1={f1e:.2f} λάθος Exact={fpe}")
    gp, gr, gfp = guarded_stats(scores, labels, guard_ok, t_guard)
    blocked_same = sum(lab == "same" and not ok for lab, ok in zip(labels, guard_ok))
    print(f"Με έλεγχο (guarded):   exact = {t_guard:.4f}  ({why_guard})\n"
          f"    precision={gp:.2f} recall={gr:.2f} λάθος Exact={gfp} "
          f"(ο έλεγχος μπλόκαρε και {blocked_same} πραγματικές παραφράσεις: πάνε ως hint)")

    exact, why = (t_guard, why_guard) if args.exact_policy == "guarded" else (t_reuse, why_reuse)
    similar = min(choose_similar(scores, labels), exact)
    ps, rs, f1s, _ = prf(scores, [lab != "unrelated" for lab in labels], similar)
    print(f"\nΕπιλογή για --exact-policy {args.exact_policy}: exact = {exact:.4f}")
    print(f"similar = {similar:.4f}  precision={ps:.2f} recall={rs:.2f} F1={f1s:.2f}")

    # Τα χειρότερα λάθη: ζεύγη που δεν είναι παραφράσεις αλλά παίρνουν υψηλό score
    worst = sorted(((s, pr) for s, pr in zip(scores, pairs) if pr["label"] != "same"), key=lambda x: -x[0])[:5]
    print("\nΥψηλότερα scores σε ζεύγη που ΔΕΝ είναι παραφράσεις:")
    for s, pr in worst:
        print(f"  {s:.3f} [{pr['label']}] {pr['q1']}  <->  {pr['q2']}")

    out = args.out or (f"thresholds_{args.similarity}.json" if args.exact_policy == "guarded"
                       else f"thresholds_{args.similarity}_{args.exact_policy}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"similarity": args.similarity, "exact_policy": args.exact_policy,
                   "exact": round(exact, 4), "similar": round(similar, 4), "exact_rule": why,
                   "exact_without_guard": round(t_reuse, 4), "pairs_file": args.pairs, "n_pairs": len(pairs),
                   "scores": [{"label": lab, "score": round(s, 4)} for lab, s in zip(labels, scores)]},
                  f, indent=2, ensure_ascii=False)
    print(f"\nΓράφτηκε το {out}")


if __name__ == "__main__":
    main()
