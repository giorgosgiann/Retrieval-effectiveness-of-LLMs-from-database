"""Παράγει το benchmark των 200 ερωτήσεων και το ξεχωριστό σύνολο βαθμονόμησης.

Γράφει (στον φάκελο του repository):
  benchmark_questions.txt  - οι 200 ερωτήσεις (μία ανά γραμμή, # = σχόλιο)
  ground_truth.json        - {"1": "SELECT ...", ...} το σωστό SQL κάθε ερώτησης
  benchmark_meta.json      - ομάδα (A-E), template και συσχετίσεις κάθε ερώτησης
  calibration_pairs.json   - ζεύγη ερωτήσεων με ετικέτα, για tune_thresholds.py.
                             Δεν μοιράζονται οντότητες με το benchmark.


Χρήση:  python tools/build_benchmark.py
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# =========================================================
# Βοηθητικά για SQL (ίδιο στυλ με το αρχικό ground_truth.json)
# =========================================================
def lit(s) -> str:
    if isinstance(s, (int, float)):
        return str(s)
    return "'" + str(s).replace("'", "''") + "'"


# Τίτλοι που το IMDb γράφει αλλιώς από την ερώτηση (η ερώτηση κρατά τη συνηθισμένη γραφή).
SQL_TITLE = {"Goodfellas": "GoodFellas"}


def MOV(title: str, year: int | None = None, ttype: str = "movie") -> str:
    """Το tconst του τίτλου με τις περισσότερες ψήφους (λύνει τις συνωνυμίες)."""
    title = SQL_TITLE.get(title, title)
    y = f" AND b.startyear = {year}" if year else ""
    return (f"(SELECT b.tconst FROM imdb.title_basics b JOIN imdb.title_ratings r ON r.tconst = b.tconst "
            f"WHERE b.titletype = {lit(ttype)} AND b.primarytitle = {lit(title)}{y} ORDER BY r.numvotes DESC LIMIT 1)")


def DIR(name: str) -> str:
    """Σκηνοθέτης: ανάμεσα στους συνώνυμους, αυτός με τις περισσότερες ψήφους στις ταινίες που σκηνοθέτησε."""
    return (f"(SELECT nb.nconst FROM imdb.name_basics nb WHERE nb.primaryname = {lit(name)} "
            f"ORDER BY (SELECT COALESCE(SUM(r.numvotes), 0) FROM imdb.title_directors d JOIN imdb.title_ratings r "
            f"ON r.tconst = d.tconst WHERE d.nconst = nb.nconst) DESC LIMIT 1)")


def WRI(name: str) -> str:
    return (f"(SELECT nb.nconst FROM imdb.name_basics nb WHERE nb.primaryname = {lit(name)} "
            f"ORDER BY (SELECT COALESCE(SUM(r.numvotes), 0) FROM imdb.title_writers w JOIN imdb.title_ratings r "
            f"ON r.tconst = w.tconst WHERE w.nconst = nb.nconst) DESC LIMIT 1)")


ACTRESSES = {"Meryl Streep", "Kate Winslet", "Meg Ryan", "Natalie Portman", "Scarlett Johansson",
             "Cate Blanchett", "Julia Roberts"}


def ACT(name: str) -> str:
    prof = "actress" if name in ACTRESSES else "actor"
    return (f"(SELECT nb.nconst FROM imdb.name_basics nb WHERE nb.primaryname = {lit(name)} "
            f"AND nb.primaryprofession LIKE '%{prof}%' "
            f"ORDER BY (SELECT COALESCE(SUM(r.numvotes), 0) FROM imdb.title_principals p JOIN imdb.title_ratings r "
            f"ON r.tconst = p.tconst WHERE p.nconst = nb.nconst) DESC LIMIT 1)")


def PERS(name: str) -> str:
    """Οποιοδήποτε πρόσωπο (κάθε κατηγορία του title_principals)."""
    return (f"(SELECT nb.nconst FROM imdb.name_basics nb WHERE nb.primaryname = {lit(name)} "
            f"ORDER BY (SELECT COALESCE(SUM(r.numvotes), 0) FROM imdb.title_principals p JOIN imdb.title_ratings r "
            f"ON r.tconst = p.tconst WHERE p.nconst = nb.nconst) DESC LIMIT 1)")


CAST = "p.category IN ('actor', 'actress')"


def show(m) -> str:
    """('The Matrix', 1999) -> 'The Matrix (1999)'"""
    if isinstance(m, tuple):
        return f"{m[0]} ({m[1]})"
    return m


def mov(m) -> str:
    return MOV(m[0], m[1]) if isinstance(m, tuple) else MOV(m)


# =========================================================
# Templates: (βασική διατύπωση, παράφραση, SQL)
# Κάθε template παίρνει ένα dict e με τις παραμέτρους.
# =========================================================
def t_director(e):
    return ("Who directed the movie {m}?", "Can you tell me the name of the director of {m}?",
            f"SELECT n.primaryname FROM imdb.title_directors d JOIN imdb.name_basics n ON n.nconst = d.nconst "
            f"WHERE d.tconst = {mov(e['m'])}")


def t_actors(e):
    return ("Which actors starred in the movie {m}?", "Who played in {m}?",
            f"SELECT n.primaryname FROM imdb.title_principals p JOIN imdb.name_basics n ON n.nconst = p.nconst "
            f"WHERE p.tconst = {mov(e['m'])} AND {CAST}")


def t_count_directed(e):
    return ("How many movies did {p} direct?", "What is the total number of films directed by {p}?",
            f"SELECT COUNT(*) FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"WHERE d.nconst = {DIR(e['p'])} AND b.titletype = 'movie'")


def t_year(e):
    return ("What year was the movie {m} released?", "When did the film {m} come out?",
            f"SELECT b.startyear FROM imdb.title_basics b WHERE b.tconst = {mov(e['m'])}")


def t_rating(e):
    return ("What is the IMDb rating of the movie {m}?", "Tell me the IMDb rating for {m}.",
            f"SELECT r.averagerating FROM imdb.title_ratings r WHERE r.tconst = {mov(e['m'])}")


def t_acted_between(e):
    return ("List the movies {p} acted in between {y1} and {y2}.",
            "Which films feature {p} released from {y1} to {y2}?",
            f"SELECT DISTINCT b.primarytitle FROM imdb.title_principals p JOIN imdb.title_basics b ON b.tconst = p.tconst "
            f"WHERE p.nconst = {ACT(e['p'])} AND {CAST} AND b.titletype = 'movie' "
            f"AND b.startyear BETWEEN {e['y1']} AND {e['y2']}")


def t_genres(e):
    return ("What are the genres of the movie {m}?", "What genres does {m} belong to?",
            f"SELECT g.genre FROM imdb.title_genres g WHERE g.tconst = {mov(e['m'])}")


def t_votes(e):
    return ("How many votes does the movie {m} have?", "What is the number of votes for {m}?",
            f"SELECT r.numvotes FROM imdb.title_ratings r WHERE r.tconst = {mov(e['m'])}")


def t_writers(e):
    return ("Who wrote the movie {m}?", "Who is the screenwriter of {m}?",
            f"SELECT n.primaryname FROM imdb.title_writers w JOIN imdb.name_basics n ON n.nconst = w.nconst "
            f"WHERE w.tconst = {mov(e['m'])}")


def t_runtime(e):
    return ("What is the runtime of the movie {m}?", "How long is the movie {m}?",
            f"SELECT b.runtimeminutes FROM imdb.title_basics b WHERE b.tconst = {mov(e['m'])}")


def _principal_names(e, category):
    # DISTINCT: το title_principals μπορεί να έχει το ίδιο πρόσωπο σε δύο γραμμές (π.χ. δύο ρόλοι)
    return (f"SELECT DISTINCT n.primaryname FROM imdb.title_principals p JOIN imdb.name_basics n ON n.nconst = p.nconst "
            f"WHERE p.tconst = {mov(e['m'])} AND p.category = {lit(category)}")


def t_composer(e):
    return ("Who composed the music for the movie {m}?", "Who is the composer of the film score of {m}?",
            _principal_names(e, "composer"))


def t_death_year(e):
    return ("In what year did {p} die?", "When did {p} pass away?",
            f"SELECT nb.deathyear FROM imdb.name_basics nb WHERE nb.nconst = {PERS(e['p'])}")


def t_cinematographer(e):
    return ("Who was the cinematographer of the movie {m}?", "Who did the cinematography for {m}?",
            _principal_names(e, "cinematographer"))


def t_list_directed(e):
    return ("Which movies did {p} direct?", "List all the films directed by {p}.",
            f"SELECT DISTINCT b.primarytitle FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"WHERE d.nconst = {DIR(e['p'])} AND b.titletype = 'movie'")


def t_producers(e):
    return ("Who produced the movie {m}?", "Who were the producers of {m}?", _principal_names(e, "producer"))


def t_list_written(e):
    return ("Which movies did {p} write?", "List the films written by {p}.",
            f"SELECT DISTINCT b.primarytitle FROM imdb.title_writers w JOIN imdb.title_basics b ON b.tconst = w.tconst "
            f"WHERE w.nconst = {WRI(e['p'])} AND b.titletype = 'movie'")


def t_count_directed_between(e):
    return ("How many movies did {p} direct between {y1} and {y2}?",
            "What is the number of films {p} directed from {y1} to {y2}?",
            f"SELECT COUNT(*) FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"WHERE d.nconst = {DIR(e['p'])} AND b.titletype = 'movie' AND b.startyear BETWEEN {e['y1']} AND {e['y2']}")


def t_actresses(e):
    return ("Which actresses appeared in the movie {m}?", "Name the actresses in the cast of {m}.",
            _principal_names(e, "actress"))


def t_year_votes(e):
    return ("Which movies released in {y} have more than {v} votes?", "List the {y} films with over {v} votes.",
            f"SELECT b.primarytitle FROM imdb.title_basics b JOIN imdb.title_ratings r ON r.tconst = b.tconst "
            f"WHERE b.titletype = 'movie' AND b.startyear = {e['y']} AND r.numvotes > {e['v']}")


def t_tv_rating(e):
    return ("What is the IMDb rating of the TV series {s}?", "How is the TV show {s} rated on IMDb?",
            f"SELECT r.averagerating FROM imdb.title_ratings r WHERE r.tconst = {MOV(e['s'], ttype='tvSeries')}")


def t_count_written(e):
    return ("How many movies did {p} write?", "What is the number of films written by {p}?",
            f"SELECT COUNT(DISTINCT b.tconst) FROM imdb.title_writers w JOIN imdb.title_basics b ON b.tconst = w.tconst "
            f"WHERE w.nconst = {WRI(e['p'])} AND b.titletype = 'movie'")


def t_professions(e):
    return ("What are the primary professions of {p}?", "What does {p} do professionally according to IMDb?",
            f"SELECT nb.primaryprofession FROM imdb.name_basics nb WHERE nb.nconst = {PERS(e['p'])}")


def t_original_title(e):
    return ("What is the original title of the movie {m}?", "Under what original title was {m} released?",
            f"SELECT b.originaltitle FROM imdb.title_basics b WHERE b.tconst = {mov(e['m'])}")


def t_actor_most_voted(e):
    return ("What is the most voted movie {p} acted in?", "Which film starring {p} has the most votes?",
            f"SELECT b.primarytitle FROM imdb.title_principals p JOIN imdb.title_basics b ON b.tconst = p.tconst "
            f"JOIN imdb.title_ratings r ON r.tconst = b.tconst WHERE p.nconst = {ACT(e['p'])} AND {CAST} "
            f"AND b.titletype = 'movie' ORDER BY r.numvotes DESC LIMIT 1")


def t_count_year(e):
    return ("How many movies were released in {y}?", "What is the number of films that came out in {y}?",
            f"SELECT COUNT(*) FROM imdb.title_basics b WHERE b.titletype = 'movie' AND b.startyear = {e['y']}")


def t_count_genre_year(e):
    return ("How many {g} movies were released in {y}?", "What is the number of {g} films from {y}?",
            f"SELECT COUNT(*) FROM imdb.title_basics b JOIN imdb.title_genres g ON g.tconst = b.tconst "
            f"WHERE b.titletype = 'movie' AND b.startyear = {e['y']} AND g.genre = {lit(e['g'])}")


def t_director_most_voted(e):
    return ("Which movie directed by {p} has the most votes?", "What is the most voted film by director {p}?",
            f"SELECT b.primarytitle FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"JOIN imdb.title_ratings r ON r.tconst = b.tconst WHERE d.nconst = {DIR(e['p'])} AND b.titletype = 'movie' "
            f"ORDER BY r.numvotes DESC LIMIT 1")


def t_count_writers(e):
    return ("How many writers does the movie {m} have?", "What is the number of credited writers of {m}?",
            f"SELECT COUNT(DISTINCT w.nconst) FROM imdb.title_writers w WHERE w.tconst = {mov(e['m'])}")


def t_acted_in_year(e):
    return ("Which movies did {p} act in during {y}?", "List the films {p} appeared in that were released in {y}.",
            f"SELECT DISTINCT b.primarytitle FROM imdb.title_principals p JOIN imdb.title_basics b ON b.tconst = p.tconst "
            f"WHERE p.nconst = {ACT(e['p'])} AND {CAST} AND b.titletype = 'movie' AND b.startyear = {e['y']}")


def t_count_cast(e):
    return ("How many actors and actresses are credited in the movie {m}?",
            "What is the number of cast members listed for {m}?",
            f"SELECT COUNT(DISTINCT p.nconst) FROM imdb.title_principals p WHERE p.tconst = {mov(e['m'])} AND {CAST}")


# ---------------------------------------------------------
# Templates για hard negatives (ζεύγη με αντίθετο περιορισμό)
# ---------------------------------------------------------
def d_count_year(e, op):
    word = {">": "after", "<": "before"}[op]
    return (f"How many movies did {e['p']} direct {word} {e['y']}?",
            f"SELECT COUNT(*) FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"WHERE d.nconst = {DIR(e['p'])} AND b.titletype = 'movie' AND b.startyear {op} {e['y']}")


def d_rating(e, op):
    word = {">": "above", "<": "below"}[op]
    return (f"Which movies directed by {e['p']} have a rating {word} {e['x']}?",
            f"SELECT DISTINCT b.primarytitle FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"JOIN imdb.title_ratings r ON r.tconst = b.tconst WHERE d.nconst = {DIR(e['p'])} AND b.titletype = 'movie' "
            f"AND r.averagerating {op} {e['x']}")


def d_best(e, direction):
    word = {"DESC": "highest", "ASC": "lowest"}[direction]
    return (f"What is the {word} rated movie directed by {e['p']}?",
            f"SELECT b.primarytitle FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"JOIN imdb.title_ratings r ON r.tconst = b.tconst WHERE d.nconst = {DIR(e['p'])} AND b.titletype = 'movie' "
            f"ORDER BY r.averagerating {direction}, r.numvotes DESC LIMIT 1")


def d_length(e, direction):
    word = {"DESC": "longest", "ASC": "shortest"}[direction]
    return (f"What is the {word} movie directed by {e['p']}?",
            f"SELECT b.primarytitle FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"WHERE d.nconst = {DIR(e['p'])} AND b.titletype = 'movie' AND b.runtimeminutes IS NOT NULL "
            f"ORDER BY b.runtimeminutes {direction} LIMIT 1")


def d_first_last(e, direction):
    word = {"ASC": "first", "DESC": "last"}[direction]
    return (f"What was the {word} movie directed by {e['p']}?",
            f"SELECT b.primarytitle FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"WHERE d.nconst = {DIR(e['p'])} AND b.titletype = 'movie' AND b.startyear IS NOT NULL "
            f"ORDER BY b.startyear {direction} LIMIT 1")


def d_wrote_directed(e, role):
    if role == "writer":
        return t_writers(e)[0].format(m=show(e["m"])), t_writers(e)[2]
    return t_director(e)[0].format(m=show(e["m"])), t_director(e)[2]


def d_votes(e, op):
    word = {">": "more than", "<": "fewer than"}[op]
    return (f"Which movies directed by {e['p']} have {word} {e['v']} votes?",
            f"SELECT DISTINCT b.primarytitle FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"JOIN imdb.title_ratings r ON r.tconst = b.tconst WHERE d.nconst = {DIR(e['p'])} AND b.titletype = 'movie' "
            f"AND r.numvotes {op} {e['v']}")


# ---------------------------------------------------------
# Σύνθετα (ομάδα E)
# ---------------------------------------------------------
def e_shared_cast(m1, m2, distinct=True):
    # distinct=False μόνο για την ερώτηση Pulp Fiction / Django Unchained (το ground truth της δεν αλλάζει)
    return (f"Which actors appeared in both {show(m1)} and {show(m2)}?",
            f"SELECT {'DISTINCT ' if distinct else ''}n.primaryname FROM imdb.title_principals p JOIN imdb.name_basics n ON n.nconst = p.nconst "
            f"WHERE p.tconst = {mov(m1)} AND {CAST} AND p.nconst IN (SELECT p2.nconst FROM imdb.title_principals p2 "
            f"WHERE p2.tconst = {mov(m2)} AND p2.category IN ('actor', 'actress'))")


def e_top_director(p, n, v, wording="highest rated movies directed by {p} with at least {v} votes"):
    return (f"What are the top {n} " + wording.format(p=p, v=v) + "?",
            f"SELECT b.primarytitle FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"JOIN imdb.title_ratings r ON r.tconst = b.tconst WHERE d.nconst = {DIR(p)} AND b.titletype = 'movie' "
            f"AND r.numvotes >= {v} ORDER BY r.averagerating DESC, r.numvotes DESC LIMIT {n}")


def e_avg_rating_director(p):
    return (f"What is the average rating of movies directed by {p}?",
            f"SELECT AVG(r.averagerating) FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"JOIN imdb.title_ratings r ON r.tconst = b.tconst WHERE d.nconst = {DIR(p)} AND b.titletype = 'movie'")


def e_two_actors(a1, a2):
    return (f"Which movies did {a1} and {a2} both appear in?",
            f"SELECT DISTINCT b.primarytitle FROM imdb.title_principals p1 JOIN imdb.title_principals p2 "
            f"ON p2.tconst = p1.tconst JOIN imdb.title_basics b ON b.tconst = p1.tconst WHERE p1.nconst = {ACT(a1)} "
            f"AND p2.nconst = {ACT(a2)} AND p1.category IN ('actor', 'actress') AND p2.category IN ('actor', 'actress') "
            f"AND b.titletype = 'movie'")


def e_count_year_rating(y, x):
    return (f"How many movies were released in {y} with a rating above {x}?",
            f"SELECT COUNT(*) FROM imdb.title_basics b JOIN imdb.title_ratings r ON r.tconst = b.tconst "
            f"WHERE b.titletype = 'movie' AND b.startyear = {y} AND r.averagerating > {x}")


def e_frequent_actor(p):
    return (f"Which actor has appeared in the most movies directed by {p}?",
            f"SELECT n.primaryname FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"JOIN imdb.title_principals p ON p.tconst = d.tconst JOIN imdb.name_basics n ON n.nconst = p.nconst "
            f"WHERE d.nconst = {DIR(p)} AND b.titletype = 'movie' AND {CAST} AND p.nconst <> d.nconst "
            f"GROUP BY n.nconst, n.primaryname ORDER BY COUNT(DISTINCT p.tconst) DESC LIMIT 1")


def e_longest_director(p):
    return d_length({"p": p}, "DESC")


def e_count_actor(a):
    return (f"How many movies has {a} acted in?",
            f"SELECT COUNT(DISTINCT b.tconst) FROM imdb.title_principals p JOIN imdb.title_basics b ON b.tconst = p.tconst "
            f"WHERE p.nconst = {ACT(a)} AND {CAST} AND b.titletype = 'movie'")


def e_actor_rating(a, x):
    return (f"Which movies starring {a} have a rating above {x}?",
            f"SELECT DISTINCT b.primarytitle FROM imdb.title_principals p JOIN imdb.title_basics b ON b.tconst = p.tconst "
            f"JOIN imdb.title_ratings r ON r.tconst = b.tconst WHERE p.nconst = {ACT(a)} AND {CAST} "
            f"AND b.titletype = 'movie' AND r.averagerating > {x}")


def e_birth_year(p):
    return (f"What is the birth year of {p}?",
            f"SELECT nb.birthyear FROM imdb.name_basics nb WHERE nb.nconst = {DIR(p)}")


def e_write_direct(p):
    return (f"Which movies did {p} both write and direct?",
            f"SELECT DISTINCT b.primarytitle FROM imdb.title_directors d JOIN imdb.title_writers w ON w.tconst = d.tconst "
            f"AND w.nconst = d.nconst JOIN imdb.title_basics b ON b.tconst = d.tconst WHERE d.nconst = {DIR(p)} "
            f"AND b.titletype = 'movie'")


def e_avg_runtime(p):
    return (f"What is the average runtime of movies directed by {p}?",
            f"SELECT AVG(b.runtimeminutes) FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"WHERE d.nconst = {DIR(p)} AND b.titletype = 'movie' AND b.runtimeminutes IS NOT NULL")


def e_year_best(y, v):
    return (f"Which movie released in {y} has the highest rating among those with more than {v} votes?",
            f"SELECT b.primarytitle FROM imdb.title_basics b JOIN imdb.title_ratings r ON r.tconst = b.tconst "
            f"WHERE b.titletype = 'movie' AND b.startyear = {y} AND r.numvotes > {v} "
            f"ORDER BY r.averagerating DESC, r.numvotes DESC LIMIT 1")


NUM_WORDS = {3: "three", 5: "five"}


def e_year_top(y, n, v):
    return (f"What are the {NUM_WORDS[n]} highest rated movies of {y} with at least {v} votes?",
            f"SELECT b.primarytitle FROM imdb.title_basics b JOIN imdb.title_ratings r ON r.tconst = b.tconst "
            f"WHERE b.titletype = 'movie' AND b.startyear = {y} AND r.numvotes >= {v} "
            f"ORDER BY r.averagerating DESC, r.numvotes DESC LIMIT {n}")


def _actor_director_from(a, p):
    return (f"FROM imdb.title_principals p JOIN imdb.title_directors d ON d.tconst = p.tconst "
            f"JOIN imdb.title_basics b ON b.tconst = p.tconst WHERE p.nconst = {ACT(a)} AND {CAST} "
            f"AND d.nconst = {DIR(p)} AND b.titletype = 'movie'")


def e_actor_director(a, p):
    return (f"Which movies directed by {p} did {a} act in?",
            f"SELECT DISTINCT b.primarytitle {_actor_director_from(a, p)}")


def e_count_actor_director(a, p):
    return (f"How many movies directed by {p} feature {a}?",
            f"SELECT COUNT(DISTINCT b.tconst) {_actor_director_from(a, p)}")


def e_count_directors_of_actor(a):
    return (f"With how many different directors has {a} worked on movies as an actor?",
            f"SELECT COUNT(DISTINCT d.nconst) FROM imdb.title_principals p JOIN imdb.title_directors d "
            f"ON d.tconst = p.tconst JOIN imdb.title_basics b ON b.tconst = p.tconst WHERE p.nconst = {ACT(a)} "
            f"AND {CAST} AND b.titletype = 'movie'")


def e_top_genre_director(p):
    return (f"Which genre appears most often among the movies directed by {p}?",
            f"SELECT g.genre FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"JOIN imdb.title_genres g ON g.tconst = b.tconst WHERE d.nconst = {DIR(p)} AND b.titletype = 'movie' "
            f"GROUP BY g.genre ORDER BY COUNT(DISTINCT b.tconst) DESC, g.genre ASC LIMIT 1")


def e_avg_rating_genre_year(g, y, v):
    return (f"What is the average rating of {g} movies released in {y} with at least {v} votes?",
            f"SELECT AVG(r.averagerating) FROM imdb.title_basics b JOIN imdb.title_ratings r ON r.tconst = b.tconst "
            f"JOIN imdb.title_genres g ON g.tconst = b.tconst WHERE b.titletype = 'movie' AND b.startyear = {y} "
            f"AND g.genre = {lit(g)} AND r.numvotes >= {v}")


def e_prolific_directors(k, x, v):
    return (f"Which directors have directed at least {k} movies rated above {x} with at least {v} votes?",
            f"SELECT n.primaryname FROM imdb.title_directors d JOIN imdb.title_basics b ON b.tconst = d.tconst "
            f"JOIN imdb.title_ratings r ON r.tconst = b.tconst JOIN imdb.name_basics n ON n.nconst = d.nconst "
            f"WHERE b.titletype = 'movie' AND r.averagerating > {x} AND r.numvotes >= {v} "
            f"GROUP BY n.nconst, n.primaryname HAVING COUNT(DISTINCT b.tconst) >= {k}")


def e_writer_director_of(m):
    return (f"Which people both wrote and directed the movie {show(m)}?",
            f"SELECT n.primaryname FROM imdb.title_writers w JOIN imdb.title_directors d ON d.tconst = w.tconst "
            f"AND d.nconst = w.nconst JOIN imdb.name_basics n ON n.nconst = w.nconst WHERE w.tconst = {mov(m)}")


def e_actor_best(a, v):
    return (f"What is the highest rated movie starring {a} with at least {v} votes?",
            f"SELECT b.primarytitle FROM imdb.title_principals p JOIN imdb.title_basics b ON b.tconst = p.tconst "
            f"JOIN imdb.title_ratings r ON r.tconst = b.tconst WHERE p.nconst = {ACT(a)} AND {CAST} "
            f"AND b.titletype = 'movie' AND r.numvotes >= {v} ORDER BY r.averagerating DESC, r.numvotes DESC LIMIT 1")


# =========================================================
# Ορισμός του benchmark
# =========================================================
# (template, οντότητα για A/B, οντότητα για C (1η), οντότητα για C (2η) ή None)
BASIC = [
    (t_director, {"m": "Pulp Fiction"}, {"m": "The Dark Knight"}, {"m": "Goodfellas"}),
    (t_actors, {"m": ("The Matrix", 1999)}, {"m": "Forrest Gump"}, {"m": "Saving Private Ryan"}),
    (t_count_directed, {"p": "Steven Spielberg"}, {"p": "Quentin Tarantino"}, {"p": "Stanley Kubrick"}),
    (t_year, {"m": "Inception"}, {"m": "The Shawshank Redemption"}, {"m": "The Green Mile"}),
    (t_rating, {"m": "The Dark Knight"}, {"m": ("Gladiator", 2000)}, {"m": "Schindler's List"}),
    (t_acted_between, {"p": "Leonardo DiCaprio", "y1": 2010, "y2": 2015},
     {"p": "Tom Hanks", "y1": 2000, "y2": 2005}, {"p": "Brad Pitt", "y1": 1995, "y2": 2000}),
    (t_genres, {"m": "Interstellar"}, {"m": "The Silence of the Lambs"}, {"m": "Back to the Future"}),
    (t_votes, {"m": "Fight Club"}, {"m": "Inception"}, {"m": "The Prestige"}),
    (t_writers, {"m": "The Godfather"}, {"m": "Pulp Fiction"}, {"m": "Memento"}),
    (t_runtime, {"m": ("Titanic", 1997)}, {"m": "The Godfather"}, {"m": "Braveheart"}),
    # --- νέα templates ---
    (t_composer, {"m": ("The Lion King", 1994)}, {"m": "Jurassic Park"}, {"m": "The Good, the Bad and the Ugly"}),
    (t_death_year, {"p": "Alfred Hitchcock"}, {"p": "Stanley Kubrick"}, {"p": "Heath Ledger"}),
    (t_cinematographer, {"m": ("Blade Runner", 1982)}, {"m": "The Revenant"}, {"m": "Skyfall"}),
    (t_list_directed, {"p": "Denis Villeneuve"}, {"p": "Wes Anderson"}, {"p": "Sofia Coppola"}),
    (t_producers, {"m": "The Social Network"}, {"m": ("Whiplash", 2014)}, {"m": ("Parasite", 2019)}),
    (t_list_written, {"p": "Aaron Sorkin"}, {"p": "Charlie Kaufman"}, {"p": "Jonathan Nolan"}),
    (t_count_directed_between, {"p": "Martin Scorsese", "y1": 1990, "y2": 1999},
     {"p": "Ridley Scott", "y1": 2000, "y2": 2010}, {"p": "Clint Eastwood", "y1": 2000, "y2": 2009}),
    (t_actresses, {"m": "La La Land"}, {"m": "Black Swan"}, {"m": "Pretty Woman"}),
    (t_year_votes, {"y": 2008, "v": 1000000}, {"y": 2014, "v": 1000000}, {"y": 1999, "v": 1000000}),
    (t_tv_rating, {"s": "Breaking Bad"}, {"s": "Game of Thrones"}, {"s": "The Wire"}),
    (t_count_written, {"p": "Stephen King"}, {"p": "Woody Allen"}, None),
    (t_professions, {"p": "Clint Eastwood"}, {"p": "Quentin Tarantino"}, None),
    (t_original_title, {"m": "Spirited Away"}, {"m": "Life Is Beautiful"}, None),
    (t_actor_most_voted, {"p": "Keanu Reeves"}, {"p": "Christian Bale"}, None),
    (t_count_year, {"y": 1994}, {"y": 2005}, None),
    (t_count_genre_year, {"g": "Horror", "y": 2018}, {"g": "Western", "y": 1965}, None),
    (t_director_most_voted, {"p": "Tim Burton"}, {"p": "Francis Ford Coppola"}, None),
    (t_count_writers, {"m": "Casablanca"}, {"m": "Toy Story"}, None),
    (t_acted_in_year, {"p": "Harrison Ford", "y": 1982}, {"p": "Natalie Portman", "y": 2010}, None),
    (t_count_cast, {"m": ("Heat", 1995)}, {"m": "The Usual Suspects"}, None),
]

# 15 ζεύγη hard negatives: (συνάρτηση, οντότητα, 1η επιλογή, 2η επιλογή)
HARD_NEGATIVES = [
    (d_count_year, {"p": "Christopher Nolan", "y": 2010}, ">", "<"),
    (d_rating, {"p": "Steven Spielberg", "x": 8}, ">", "<"),   # το αρχικό ζεύγος: above 8 / below 7 (βλ. παρακάτω)
    (d_best, {"p": "Quentin Tarantino"}, "DESC", "ASC"),
    (d_count_year, {"p": "Martin Scorsese", "y": 2000}, ">", "<"),
    (d_rating, {"p": "Clint Eastwood", "x": 7}, ">", "<"),
    (d_rating, {"p": "Ridley Scott", "x": 7}, ">", "<"),
    (d_best, {"p": "Stanley Kubrick"}, "DESC", "ASC"),
    (d_best, {"p": "David Fincher"}, "DESC", "ASC"),
    (d_length, {"p": "James Cameron"}, "DESC", "ASC"),
    (d_length, {"p": "Alfred Hitchcock"}, "DESC", "ASC"),
    (d_first_last, {"p": "Sergio Leone"}, "ASC", "DESC"),
    (d_first_last, {"p": "Akira Kurosawa"}, "ASC", "DESC"),
    (d_wrote_directed, {"m": "Alien"}, "writer", "director"),
    (d_wrote_directed, {"m": "Jaws"}, "writer", "director"),
    (d_votes, {"p": "David Lynch", "v": 100000}, ">", "<"),
]

COMPLEX_ORIG = [
    e_shared_cast("Pulp Fiction", "Django Unchained", distinct=False),
    e_top_director("Martin Scorsese", 5, 100000),
    e_avg_rating_director("Christopher Nolan"),
    e_two_actors("Brad Pitt", "George Clooney"),
    e_count_year_rating(1994, 8),
    e_frequent_actor("Martin Scorsese"),
    e_longest_director("Peter Jackson"),
    e_count_actor("Tom Hanks"),
    e_actor_rating("Brad Pitt", 8),
    e_birth_year("Christopher Nolan"),
    e_write_direct("Quentin Tarantino"),
    e_avg_runtime("Steven Spielberg"),
    e_year_best(2010, 500000),
    e_year_top(1999, 3, 50000),
]

COMPLEX_NEW = [
    e_shared_cast("The Godfather", "The Godfather Part II"),
    e_shared_cast(("Ocean's Eleven", 2001), "Ocean's Twelve"),
    e_shared_cast("The Lord of the Rings: The Fellowship of the Ring", "The Lord of the Rings: The Two Towers"),
    e_shared_cast("Batman Begins", "The Dark Knight Rises"),
    e_top_director("Steven Spielberg", 3, 200000),
    e_top_director("Christopher Nolan", 3, 500000),
    e_top_director("Stanley Kubrick", 5, 100000),
    e_two_actors("Robert De Niro", "Al Pacino"),
    e_two_actors("Tom Hanks", "Meg Ryan"),
    e_two_actors("Ben Affleck", "Matt Damon"),
    e_two_actors("Leonardo DiCaprio", "Kate Winslet"),
    e_count_year_rating(2000, 8),
    e_count_year_rating(2015, 7.5),
    e_count_year_rating(1980, 8),
    e_frequent_actor("Quentin Tarantino"),
    e_frequent_actor("Steven Spielberg"),
    e_frequent_actor("Christopher Nolan"),
    e_actor_rating("Leonardo DiCaprio", 8),
    e_actor_rating("Tom Hanks", 8),
    e_actor_rating("Morgan Freeman", 8),
    e_write_direct("Christopher Nolan"),
    e_write_direct("Woody Allen"),
    e_write_direct("James Cameron"),
    e_avg_runtime("Stanley Kubrick"),
    e_avg_runtime("Christopher Nolan"),
    e_year_best(1994, 500000),
    e_year_best(2008, 500000),
    e_year_top(1994, 3, 50000),
    e_year_top(2019, 3, 50000),
    e_actor_director("Leonardo DiCaprio", "Martin Scorsese"),
    e_actor_director("Brad Pitt", "David Fincher"),
    e_actor_director("Samuel L. Jackson", "Quentin Tarantino"),
    e_actor_director("Tom Hanks", "Steven Spielberg"),
    e_count_directors_of_actor("Tom Hanks"),
    e_count_directors_of_actor("Leonardo DiCaprio"),
    e_top_genre_director("Alfred Hitchcock"),
    e_top_genre_director("Steven Spielberg"),
    e_avg_rating_genre_year("Horror", 2018, 10000),
    e_avg_rating_genre_year("Comedy", 2000, 10000),
    e_prolific_directors(5, 8, 100000),
    e_writer_director_of("Inception"),
    e_writer_director_of(("The Matrix", 1999)),
    e_count_actor_director("Robert De Niro", "Martin Scorsese"),
    e_count_actor_director("Johnny Depp", "Tim Burton"),
    e_actor_best("Denzel Washington", 100000),
    e_actor_best("Meryl Streep", 100000),
]


def fmt(template_str: str, e: dict) -> str:
    vals = dict(e)
    if "m" in vals:
        vals["m"] = show(vals["m"])
    return template_str.format(**vals)


def build_benchmark():
    items = []  # dicts: question, sql, group, template, extra meta

    def add(q, sql, group, template, **meta):
        items.append({"question": q, "sql": sql, "group": group, "template": template, **meta})

    # A: βασικές (cold start)
    a_ids = []
    for tmpl, ea, _, _ in BASIC:
        base, _, sql = tmpl(ea)
        add(fmt(base, ea), sql, "A", tmpl.__name__)
        a_ids.append(len(items))
    # B: παραφράσεις των A (ίδια οντότητα, ίδιο SQL)
    for (tmpl, ea, _, _), a_id in zip(BASIC, a_ids):
        _, para, sql = tmpl(ea)
        add(fmt(para, ea), sql, "B", tmpl.__name__, paraphrase_of=a_id)
    # C: ίδιο template, άλλη οντότητα (πρώτα όλα τα templates μία φορά, μετά τα 20 πρώτα ξανά)
    for (tmpl, _, ec, _), a_id in zip(BASIC, a_ids):
        base, _, sql = tmpl(ec)
        add(fmt(base, ec), sql, "C", tmpl.__name__, same_template_as=a_id)
    for (tmpl, _, _, ec2), a_id in zip(BASIC, a_ids):
        if ec2 is None:
            continue
        base, _, sql = tmpl(ec2)
        add(fmt(base, ec2), sql, "C", tmpl.__name__, same_template_as=a_id)
    # D: hard negatives σε ζεύγη
    for i, (fn, e, first, second) in enumerate(HARD_NEGATIVES):
        q1, s1 = fn(e, first)
        if i == 1:  # αρχικό ζεύγος Spielberg: above 8 / below 7
            q2, s2 = fn({**e, "x": 7}, second)
        else:
            q2, s2 = fn(e, second)
        add(q1, s1, "D", fn.__name__)
        add(q2, s2, "D", fn.__name__, opposite_of=len(items))
    # E: σύνθετες
    for q, sql in COMPLEX_ORIG + COMPLEX_NEW:
        add(q, sql, "E", "complex")
    return items


# =========================================================
# Σύνολο βαθμονόμησης (οντότητες που ΔΕΝ υπάρχουν στο benchmark)
# =========================================================
# Ένα στοιχείο για κάθε template του benchmark: (template, e1, e2, e3).
# e1 δίνει τις παραφράσεις· e2, e3 είναι η «άλλη οντότητα» (δύσκολα αρνητικά για το όριο exact).
CAL_BASIC = [
    (t_director, {"m": "The Truman Show"}, {"m": "Good Will Hunting"}, {"m": "Rear Window"}),
    (t_actors, {"m": "The Big Lebowski"}, {"m": ("Fargo", 1996)}, {"m": "Dead Poets Society"}),
    (t_count_directed, {"p": "Billy Wilder"}, {"p": "Kathryn Bigelow"}, {"p": "Spike Lee"}),
    (t_year, {"m": "Amadeus"}, {"m": "Zodiac"}, {"m": ("Rocky", 1976)}),
    (t_rating, {"m": "Gone Girl"}, {"m": ("Get Out", 2017)}, {"m": ("Prisoners", 2013)}),
    (t_acted_between, {"p": "Tom Cruise", "y1": 1990, "y2": 1999},
     {"p": "Cate Blanchett", "y1": 2003, "y2": 2007}, {"p": "Matthew McConaughey", "y1": 2010, "y2": 2015}),
    (t_genres, {"m": "Mad Max: Fury Road"}, {"m": ("Arrival", 2016)}, {"m": ("Inside Out", 2015)}),
    (t_votes, {"m": "The Pianist"}, {"m": "Cast Away"}, {"m": "Ratatouille"}),
    (t_writers, {"m": "No Country for Old Men"}, {"m": "The Grand Budapest Hotel"}, {"m": ("Chinatown", 1974)}),
    (t_runtime, {"m": "Apocalypse Now"}, {"m": "Taxi Driver"}, {"m": "Lawrence of Arabia"}),
    (t_composer, {"m": ("Psycho", 1960)}, {"m": "Vertigo"}, {"m": "Chariots of Fire"}),
    (t_death_year, {"p": "Billy Wilder"}, {"p": "Marlon Brando"}, {"p": "Audrey Hepburn"}),
    (t_cinematographer, {"m": "Barry Lyndon"}, {"m": "Children of Men"}, {"m": "Days of Heaven"}),
    (t_list_directed, {"p": "Guillermo del Toro"}, {"p": "Kathryn Bigelow"}, {"p": "Bong Joon Ho"}),
    (t_producers, {"m": ("Moonlight", 2016)}, {"m": "Amélie"}, {"m": "Birdman"}),
    (t_list_written, {"p": "Nora Ephron"}, {"p": "Paul Thomas Anderson"}, {"p": "Diablo Cody"}),
    (t_count_directed_between, {"p": "Billy Wilder", "y1": 1950, "y2": 1959},
     {"p": "Spike Lee", "y1": 1980, "y2": 1989}, {"p": "Ang Lee", "y1": 2000, "y2": 2009}),
    (t_actresses, {"m": "Thelma & Louise"}, {"m": ("Little Women", 2019)}, {"m": "Mamma Mia!"}),
    (t_year_votes, {"y": 1997, "v": 500000}, {"y": 2003, "v": 500000}, {"y": 2012, "v": 500000}),
    (t_tv_rating, {"s": "The Sopranos"}, {"s": "Stranger Things"}, {"s": "Friends"}),
    (t_count_written, {"p": "John Hughes"}, {"p": "Charlie Chaplin"}, {"p": "Ethan Coen"}),
    (t_professions, {"p": "Orson Welles"}, {"p": "Greta Gerwig"}, {"p": "Mel Gibson"}),
    (t_original_title, {"m": "City of God"}, {"m": "Pan's Labyrinth"}, {"m": ("Oldboy", 2003)}),
    (t_actor_most_voted, {"p": "Cate Blanchett"}, {"p": "Hugh Jackman"}, {"p": "Scarlett Johansson"}),
    (t_count_year, {"y": 1977}, {"y": 2012}, {"y": 1989}),
    (t_count_genre_year, {"g": "Drama", "y": 1975}, {"g": "Thriller", "y": 2001}, {"g": "Musical", "y": 1964}),
    (t_director_most_voted, {"p": "Ang Lee"}, {"p": "Danny Boyle"}, {"p": "Sidney Lumet"}),
    (t_count_writers, {"m": "Network"}, {"m": "Annie Hall"}, {"m": "The Exorcist"}),
    (t_acted_in_year, {"p": "Tom Cruise", "y": 1996}, {"p": "Julia Roberts", "y": 1990}, {"p": "Will Smith", "y": 2004}),
    (t_count_cast, {"m": "Raging Bull"}, {"m": "The Terminator"}, {"m": "Rain Man"}),
]

# Δεύτερη και τρίτη παράφραση ανά template, ώστε οι παραφράσεις να μην είναι μόνο οι διατυπώσεις του benchmark.
CAL_PARAPHRASE_2 = {
    "t_director": "Which filmmaker directed {m}?",
    "t_actors": "Who were the main actors in {m}?",
    "t_count_directed": "How many feature films has {p} directed?",
    "t_year": "In which year did {m} premiere?",
    "t_rating": "How is {m} rated on IMDb?",
    "t_acted_between": "Show the movies with {p} in the cast from {y1} until {y2}.",
    "t_genres": "Which genres is {m} classified under?",
    "t_votes": "How many IMDb users voted for {m}?",
    "t_writers": "Who wrote the screenplay for {m}?",
    "t_runtime": "How many minutes does {m} last?",
    "t_composer": "Who wrote the score for {m}?",
    "t_death_year": "What year did {p} die?",
    "t_cinematographer": "Who was the director of photography on {m}?",
    "t_list_directed": "Show me every movie that {p} directed.",
    "t_producers": "Which producers worked on {m}?",
    "t_list_written": "Show me the movies that {p} wrote.",
    "t_count_directed_between": "Count the movies {p} directed from {y1} through {y2}.",
    "t_actresses": "Which women acted in {m}?",
    "t_year_votes": "Show the movies from {y} that received more than {v} votes.",
    "t_tv_rating": "What IMDb score does the TV series {s} have?",
    "t_count_written": "How many feature films has {p} written?",
    "t_professions": "What jobs is {p} known for on IMDb?",
    "t_original_title": "What was {m} originally called?",
    "t_actor_most_voted": "Which movie with {p} in the cast has received the most votes?",
    "t_count_year": "How many films came out in {y}?",
    "t_count_genre_year": "Count the {g} movies that came out in {y}.",
    "t_director_most_voted": "Which film by {p} has received the most IMDb votes?",
    "t_count_writers": "How many people are credited as writers of {m}?",
    "t_acted_in_year": "Which {y} movies feature {p} in the cast?",
    "t_count_cast": "How many actors are in the cast of {m}?",
}

CAL_PARAPHRASE_3 = {
    "t_director": "Who was the director of {m}?",
    "t_actors": "Name the actors who appeared in {m}.",
    "t_count_directed": "What is the number of movies {p} has directed?",
    "t_year": "What was the release year of {m}?",
    "t_rating": "What rating does {m} have on IMDb?",
    "t_acted_between": "What movies did {p} star in between {y1} and {y2}?",
    "t_genres": "What kind of genres is the movie {m}?",
    "t_votes": "How many IMDb votes has {m} received?",
    "t_writers": "Who are the writers of the movie {m}?",
    "t_runtime": "What is the running time of {m}?",
    "t_composer": "Who created the music of {m}?",
    "t_death_year": "Which year did {p} die in?",
    "t_cinematographer": "Who shot the movie {m}?",
    "t_list_directed": "What films has {p} directed?",
    "t_producers": "Name the producers of the movie {m}.",
    "t_list_written": "What movies has {p} written?",
    "t_count_directed_between": "How many films were directed by {p} between {y1} and {y2}?",
    "t_actresses": "Who are the actresses in the movie {m}?",
    "t_year_votes": "What movies from {y} have over {v} votes?",
    "t_tv_rating": "What rating does the TV series {s} have on IMDb?",
    "t_count_written": "How many movies has {p} written?",
    "t_professions": "What professions does {p} have?",
    "t_original_title": "What is the original name of the movie {m}?",
    "t_actor_most_voted": "What is the most popular movie by votes that {p} acted in?",
    "t_count_year": "What is the total number of movies released in {y}?",
    "t_count_genre_year": "How many {g} films came out in {y}?",
    "t_director_most_voted": "What movie directed by {p} has the highest number of votes?",
    "t_count_writers": "How many screenwriters worked on {m}?",
    "t_acted_in_year": "What movies did {p} appear in in {y}?",
    "t_count_cast": "How many cast members does {m} have?",
}

CAL_OPPOSITES = [
    (d_count_year, {"p": "Billy Wilder", "y": 1950}, ">", "<"),
    (d_count_year, {"p": "Spike Lee", "y": 1995}, ">", "<"),
    (d_count_year, {"p": "Ang Lee", "y": 2000}, ">", "<"),
    (d_count_year, {"p": "Danny Boyle", "y": 2005}, ">", "<"),
    (d_count_year, {"p": "Kathryn Bigelow", "y": 2000}, ">", "<"),
    (d_count_year, {"p": "Guillermo del Toro", "y": 2010}, ">", "<"),
    (d_rating, {"p": "Guillermo del Toro", "x": 7}, ">", "<"),
    (d_rating, {"p": "Kathryn Bigelow", "x": 7}, ">", "<"),
    (d_rating, {"p": "Danny Boyle", "x": 7.5}, ">", "<"),
    (d_rating, {"p": "Ang Lee", "x": 7}, ">", "<"),
    (d_rating, {"p": "Spike Lee", "x": 6.5}, ">", "<"),
    (d_rating, {"p": "Orson Welles", "x": 7.5}, ">", "<"),
    (d_best, {"p": "Billy Wilder"}, "DESC", "ASC"),
    (d_best, {"p": "Bong Joon Ho"}, "DESC", "ASC"),
    (d_best, {"p": "Danny Boyle"}, "DESC", "ASC"),
    (d_best, {"p": "Ang Lee"}, "DESC", "ASC"),
    (d_best, {"p": "Sidney Lumet"}, "DESC", "ASC"),
    (d_best, {"p": "Greta Gerwig"}, "DESC", "ASC"),
    (d_length, {"p": "Guillermo del Toro"}, "DESC", "ASC"),
    (d_length, {"p": "Sidney Lumet"}, "DESC", "ASC"),
    (d_length, {"p": "Billy Wilder"}, "DESC", "ASC"),
    (d_length, {"p": "Spike Lee"}, "DESC", "ASC"),
    (d_length, {"p": "Ang Lee"}, "DESC", "ASC"),
    (d_first_last, {"p": "Billy Wilder"}, "ASC", "DESC"),
    (d_first_last, {"p": "Danny Boyle"}, "ASC", "DESC"),
    (d_first_last, {"p": "Bong Joon Ho"}, "ASC", "DESC"),
    (d_first_last, {"p": "Sidney Lumet"}, "ASC", "DESC"),
    (d_first_last, {"p": "Orson Welles"}, "ASC", "DESC"),
    (d_wrote_directed, {"m": "Taxi Driver"}, "writer", "director"),
    (d_wrote_directed, {"m": "Amadeus"}, "writer", "director"),
    (d_wrote_directed, {"m": ("Chinatown", 1974)}, "writer", "director"),
    (d_wrote_directed, {"m": ("Rocky", 1976)}, "writer", "director"),
    (d_wrote_directed, {"m": "Network"}, "writer", "director"),
    (d_wrote_directed, {"m": "Annie Hall"}, "writer", "director"),
    (d_votes, {"p": "Billy Wilder", "v": 50000}, ">", "<"),
    (d_votes, {"p": "Danny Boyle", "v": 300000}, ">", "<"),
    (d_votes, {"p": "Ang Lee", "v": 100000}, ">", "<"),
    (d_votes, {"p": "Spike Lee", "v": 50000}, ">", "<"),
    (d_votes, {"p": "Sidney Lumet", "v": 20000}, ">", "<"),
    (d_votes, {"p": "Guillermo del Toro", "v": 200000}, ">", "<"),
]


def build_calibration():
    """Ανά template: 3 παραφράσεις (same), 3 άλλη οντότητα (different_entity), 1 άσχετη. Και 40 αντίθετα."""
    pairs = []
    n = len(CAL_BASIC)
    for i, (tmpl, e1, e2, e3) in enumerate(CAL_BASIC):
        base, para, _ = tmpl(e1)
        name = tmpl.__name__
        q1 = fmt(base, e1)
        for q2 in (fmt(para, e1), fmt(CAL_PARAPHRASE_2[name], e1), fmt(CAL_PARAPHRASE_3[name], e1)):
            pairs.append({"q1": q1, "q2": q2, "label": "same"})
        # άλλη οντότητα: με την ίδια διατύπωση (το πιο δύσκολο) και με παράφραση
        pairs.append({"q1": q1, "q2": fmt(base, e2), "label": "different_entity"})
        pairs.append({"q1": q1, "q2": fmt(base, e3), "label": "different_entity"})
        pairs.append({"q1": fmt(para, e1), "q2": fmt(para, e2), "label": "different_entity"})
        # άσχετη ερώτηση: άλλο template
        t_next, e_next, _, _ = CAL_BASIC[(i + 7) % n]
        pairs.append({"q1": q1, "q2": fmt(t_next(e_next)[0], e_next), "label": "unrelated"})
    for fn, e, first, second in CAL_OPPOSITES:
        pairs.append({"q1": fn(e, first)[0], "q2": fn(e, second)[0], "label": "opposite"})
    return pairs


def check_calibration_disjoint(cal: list[dict], bench_questions: list[str]) -> list[str]:
    """Προβλήματα αν το σύνολο βαθμονόμησης μοιράζεται ερώτηση ή οντότητα με το benchmark."""
    sys.path.insert(0, ROOT)
    import cache_guard
    bench_q = set(bench_questions)
    bench_ents = set().union(*(cache_guard.extract_entities(q) for q in bench_questions))
    problems = [f"ίδια ερώτηση: {q}" for p in cal for q in (p["q1"], p["q2"]) if q in bench_q]
    cal_ents = set().union(*(cache_guard.extract_entities(q) for p in cal for q in (p["q1"], p["q2"])))
    problems += [f"κοινή οντότητα: {e}" for e in sorted(cal_ents & bench_ents)]
    return problems


def main():
    items = build_benchmark()
    if len(items) != 200:
        sys.exit(f"Αναμενόταν 200 ερωτήσεις, βγήκαν {len(items)}")
    questions = [it["question"] for it in items]
    if len(set(questions)) != len(questions):
        dup = [q for q in questions if questions.count(q) > 1]
        sys.exit(f"Διπλές ερωτήσεις: {sorted(set(dup))}")

    groups = {}
    for i, it in enumerate(items, start=1):
        groups.setdefault(it["group"], []).append(i)
    rng = {g: f"{ids[0]}-{ids[-1]}" for g, ids in groups.items()}

    header = [
        "# =====================================================================",
        "# 200 ερωτήσεις benchmark. Παράγονται από το tools/build_benchmark.py (μην το αλλάζεις με το χέρι).",
        "# Οι γραμμές με # αγνοούνται. Η αρίθμηση = Question ID (για ground_truth.json / benchmark_meta.json).",
        "#",
        f"# A ({rng['A']})  Βασικές ερωτήσεις, 30 templates            -> αναμένεται Zero-Shot (cold start)",
        f"# B ({rng['B']})  Παραφράσεις των A (ίδια οντότητα)          -> αναμένεται Exact Match, ΙΔΙΟ SQL",
        f"# C ({rng['C']}) Ίδιο template, ΑΛΛΗ οντότητα               -> αναμένεται Similar (hint), ΟΧΙ Exact",
        f"# D ({rng['D']}) Hard negatives σε ζεύγη (αντίθετος περιορισμός) -> ΟΧΙ Exact",
        f"# E ({rng['E']}) Σύνθετες ερωτήσεις (joins, aggregations)  -> Zero-Shot ή Similar",
        "# =====================================================================",
    ]
    titles = {"A": "Βασικές", "B": "Παραφράσεις των A", "C": "Ίδιο template, άλλη οντότητα",
              "D": "Hard negatives (ζεύγη)", "E": "Σύνθετες"}
    lines = header[:]
    prev = None
    for it in items:
        if it["group"] != prev:
            lines += ["", f"# --- {it['group']}: {titles[it['group']]} ---"]
            prev = it["group"]
        lines.append(it["question"])
    with open(os.path.join(ROOT, "benchmark_questions.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    with open(os.path.join(ROOT, "ground_truth.json"), "w", encoding="utf-8") as f:
        json.dump({str(i): it["sql"] for i, it in enumerate(items, start=1)}, f, indent=2, ensure_ascii=False)

    meta = {}
    for i, it in enumerate(items, start=1):
        meta[str(i)] = {k: v for k, v in it.items() if k not in ("question", "sql")}
        meta[str(i)]["question"] = it["question"]
    with open(os.path.join(ROOT, "benchmark_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)

    cal = build_calibration()
    problems = check_calibration_disjoint(cal, questions)
    if problems:
        sys.exit("Το σύνολο βαθμονόμησης επικαλύπτεται με το benchmark:\n  " + "\n  ".join(problems))
    with open(os.path.join(ROOT, "calibration_pairs.json"), "w", encoding="utf-8") as f:
        json.dump(cal, f, indent=2, ensure_ascii=False)

    counts = {g: len(ids) for g, ids in groups.items()}
    print(f"OK: {len(items)} ερωτήσεις {counts}, {len(cal)} ζεύγη βαθμονόμησης.")


if __name__ == "__main__":
    main()
