"""Φτιάχνει τον φάκελο bird_superhero/ από τα επίσημα αρχεία του BIRD Mini-Dev.

Δεν χρειάζεται να το τρέξεις: τα αρχεία που παράγει είναι ήδη στο repository. Υπάρχει για να φαίνεται
ακριβώς πώς προέκυψαν.

    python tools/build_bird_superhero.py mini_dev_pg-00000-of-00001.json BIRD_dev.sql

- Ερωτήσεις: huggingface.co/datasets/birdsql/bird_mini_dev, archive/bird_mini_dev_2025-07-04/data/
- Δεδομένα: MINIDEV_postgresql/BIRD_dev.sql από το minidev.zip (περίπου 1 GB, και οι 11 βάσεις μαζί).
  Κρατιούνται μόνο οι 10 πίνακες της Superhero, ώστε ο agent να μη βλέπει πίνακες άλλων βάσεων.

Οι ερωτήσεις, τα evidence, τα σωστά SQL και τα δεδομένα μένουν όπως τα δίνει το BIRD.
"""
import json
import os
import re
import sys

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bird_superhero")
TABLES = {"alignment", "attribute", "colour", "gender", "publisher", "race", "superhero", "hero_attribute",
          "superpower", "hero_power"}
START_RE = re.compile(r'(CREATE TABLE|COPY|ALTER TABLE ONLY) public\."?(\w+)"?[ \n(]')
END = {"CREATE TABLE": ");", "COPY": "\\.", "ALTER TABLE ONLY": ";"}

HEADER = """-- Η βάση Superhero του BIRD Mini-Dev (PostgreSQL). Παράγεται από το tools/build_bird_superhero.py.
-- Πηγή: https://github.com/bird-bench/mini_dev, άδεια CC BY-SA 4.0 (βλ. bird_superhero/README.md).
-- Φόρτωση, ως διαχειριστής (ο ρόλος imdb_reader πρέπει να υπάρχει ήδη, sql/create_readonly_role.sql):
--   createdb superhero
--   psql -d superhero -f bird_superhero/superhero.sql
\\set ON_ERROR_STOP on
SET client_encoding = 'UTF8';
BEGIN;
"""
FOOTER = """
-- Ο agent συνδέεται με τον ίδιο ρόλο μόνο για ανάγνωση όπως και στο IMDb.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO imdb_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO imdb_reader;
COMMIT;
ANALYZE;
"""


def extract_tables(lines):
    """Οι εντολές του pg_dump (πίνακες, δεδομένα, κλειδιά) που αφορούν μόνο τους TABLES."""
    end = None
    for line in lines:
        if end is None:
            m = START_RE.match(line)
            if not m or m[2] not in TABLES:
                continue
            end = END[m[1]]
        yield line
        if line.rstrip().endswith(end):
            end = None
            yield "\n"


def convert_questions(rows):
    rows = [r for r in rows if r["db_id"] == "superhero"]
    one_line = lambda s: " ".join((s or "").split())  # noqa: E731
    questions, gold, meta = [], {}, {}
    for i, r in enumerate(rows, start=1):
        evidence = one_line(r["evidence"])
        q = one_line(r["question"]) + (f" (Evidence: {evidence})" if evidence else "")
        questions.append(q)
        gold[str(i)] = r["SQL"]
        meta[str(i)] = {"question": q, "group": r["difficulty"], "bird_question_id": r["question_id"]}
    return questions, gold, meta


def main():
    questions_path, dump_path = sys.argv[1:3]
    os.makedirs(OUT, exist_ok=True)
    with open(questions_path, encoding="utf-8") as f:
        questions, gold, meta = convert_questions(json.load(f))
    with open(os.path.join(OUT, "questions.txt"), "w", encoding="utf-8") as f:
        f.write("# Οι 52 ερωτήσεις της Superhero από το BIRD Mini-Dev (έκδοση 2025-07-04), μαζί με το evidence του BIRD\n")
        f.write("\n".join(questions) + "\n")
    for name, obj in (("ground_truth.json", gold), ("meta.json", meta)):
        with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
            f.write("\n")
    with open(dump_path, encoding="utf-8") as src, open(os.path.join(OUT, "superhero.sql"), "w", encoding="utf-8") as f:
        f.write(HEADER)
        f.writelines(extract_tables(src))
        f.write(FOOTER)


if __name__ == "__main__":
    main()
