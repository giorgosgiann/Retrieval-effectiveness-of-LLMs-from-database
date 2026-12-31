"""Παράγει τη μικρή δεύτερη βάση (proof of concept) και τις 40 ερωτήσεις της, στον φάκελο bookstore/.

    python tools/build_bookstore.py

Ένα φανταστικό βιβλιοπωλείο: 7 μικροί πίνακες με καθαρά ονόματα, κανένα διπλό όνομα ή τίτλο. Τα δεδομένα
είναι επινοημένα, άρα το LLM δεν μπορεί να τα ξέρει από την εκπαίδευσή του. Έτσι φαίνεται πόσο από το
χαμηλό ποσοστό οφείλεται στη δυσκολία του IMDb και πόσο στον ίδιο τον agent.

Ομάδες όπως στο κύριο benchmark: A (1-20) βασικές, E (21-40) σύνθετες. Οι ερωτήσεις μοιάζουν με τις
αντίστοιχες του IMDb (συγγραφέας ~ σκηνοθέτης, βιβλίο ~ ταινία), ώστε να συγκρίνονται οι ομάδες A και E.
"""
import json
import os
import random
from collections import Counter

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bookstore")

AUTHORS = [
    ("Eleni Marou", 1961, "Greece"), ("Nikos Vardas", 1975, "Greece"), ("Petros Kallinis", 1948, "Greece"),
    ("Clara Whitmore", 1969, "United Kingdom"), ("Edmund Farrow", 1952, "United Kingdom"),
    ("Isla Pemberton", 1983, "United Kingdom"), ("Marcus Delaney", 1971, "United States"),
    ("Joan Hartwell", 1958, "United States"), ("Theo Lindgren", 1966, "Sweden"), ("Astrid Holmqvist", 1979, "Sweden"),
    ("Lucien Moreau", 1955, "France"), ("Camille Rousset", 1987, "France"), ("Diego Salvatierra", 1963, "Spain"),
    ("Ines Caballero", 1974, "Spain"), ("Matteo Bellandi", 1950, "Italy"), ("Greta Baumann", 1968, "Germany"),
    ("Karl Reinhold", 1977, "Germany"), ("Yuki Tanemura", 1981, "Japan"), ("Haruto Minase", 1959, "Japan"),
    ("Rosa Quintanar", 1972, "Mexico"),
]
PUBLISHERS = [("Blue Lantern Press", "United Kingdom"), ("Olive Tree Books", "Greece"),
              ("Northgate House", "United States"), ("Editions du Quai", "France"), ("Silver Birch", "Sweden"),
              ("Casa Mirador", "Spain")]
GENRES = ["Mystery", "Fantasy", "Romance", "History", "Science Fiction", "Biography"]
ADJ = ["Silent", "Crimson", "Forgotten", "Golden", "Hidden", "Broken", "Winter", "Distant", "Burning", "Paper",
       "Hollow", "Emerald"]
NOUN = ["Harbor", "Garden", "Letter", "Mountain", "Clockmaker", "River", "Lighthouse", "Orchard", "Compass", "Archive"]
FIRST = ["Anna", "Boris", "Celia", "David", "Elsa", "Felix", "Gina", "Hugo", "Irene", "Jonas"]
LAST = ["Abbott", "Brandt", "Castellan", "Dorsey"]
CITIES = ["Athens", "London", "Paris", "Berlin", "Madrid", "Stockholm"]


def no_ties(data):
    """Κάθε «ποιος έχει τα περισσότερα» πρέπει να έχει μία μόνο σωστή απάντηση."""
    price = {b[0]: float(b[7]) for b in data["books"]}
    cust_of = {o: c for o, c, _ in data["orders"]}
    copies, spent = Counter(), Counter()
    for o, b, q in data["order_items"]:
        copies[b] += q
        spent[cust_of[o]] += q * price[b]
    ratings = {}
    for _, b, _, stars in data["reviews"]:
        ratings.setdefault(b, []).append(stars)
    means = Counter({b: sum(v) / len(v) for b, v in ratings.items() if len(v) >= 6})
    tops = [Counter(b[2] for b in data["books"]), Counter(b[3] for b in data["books"]),
            Counter(b[4] for b in data["books"]), Counter(cust_of.values()), copies, spent, means]
    return all(first[1] > second[1] for first, second in (c.most_common(2) for c in tops))


def generate():
    return next(d for d in (generate_with(seed) for seed in range(2026, 2126)) if no_ties(d))


def generate_with(seed):
    rnd = random.Random(seed)
    titles = [f"The {a} {n}" for a in ADJ for n in NOUN]
    rnd.shuffle(titles)
    # Άνισος αριθμός βιβλίων ανά συγγραφέα, με έναν ξεκάθαρο πρώτο (Clara Whitmore)
    counts = [6, 5, 7, 11, 6, 4, 8, 5, 6, 3, 7, 4, 5, 6, 8, 4, 5, 6, 9, 5]
    assert sum(counts) == len(titles) == 120
    authors = [(i, *a) for i, a in enumerate(AUTHORS, 1)]
    publishers = [(i, *p) for i, p in enumerate(PUBLISHERS, 1)]
    prices = rnd.sample(range(799, 4999, 5), 120)      # όλες οι τιμές διαφορετικές: όχι ισοβαθμίες
    pages = rnd.sample(range(120, 900), 120)           # το ίδιο και οι σελίδες
    books = []
    for author_id, n in enumerate(counts, 1):
        main_genre = rnd.choice(GENRES)
        for _ in range(n):
            i = len(books) + 1
            genre = main_genre if rnd.random() < 0.5 else rnd.choice(GENRES)
            books.append((i, titles[i - 1], author_id, rnd.randint(1, 6), genre, rnd.randint(1995, 2024),
                          pages[i - 1], f"{prices[i - 1] / 100:.2f}"))
    names = [f"{f} {l}" for f in FIRST for l in LAST]
    rnd.shuffle(names)
    customers = [(i, n, rnd.choice(CITIES), rnd.randint(2018, 2024)) for i, n in enumerate(names, 1)]
    orders, items = [], []
    for i in range(1, 301):
        cust = rnd.choices(range(1, 41), weights=[3 if c % 5 == 0 else 1 for c in range(1, 41)])[0]
        orders.append((i, cust, f"{rnd.randint(2022, 2024)}-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}"))
        for b in sorted(rnd.sample(range(1, 121), rnd.randint(1, 4))):
            items.append((i, b, rnd.choice([1, 1, 1, 2, 3])))
    pairs = rnd.sample([(b, c) for b in range(1, 121) for c in range(1, 41)], 500)
    reviews = [(i, b, c, rnd.choices([1, 2, 3, 4, 5], [1, 2, 4, 6, 5])[0]) for i, (b, c) in enumerate(pairs, 1)]
    return {"publishers": publishers, "authors": authors, "books": books, "customers": customers,
            "orders": orders, "order_items": items, "reviews": reviews}


HEADER = """-- Μικρή δεύτερη βάση (φανταστικό βιβλιοπωλείο). Παράγεται από το tools/build_bookstore.py.
-- Φόρτωση, ως διαχειριστής (ο ρόλος imdb_reader πρέπει να υπάρχει ήδη, sql/create_readonly_role.sql):
--   createdb bookstore
--   psql -d bookstore -f bookstore/bookstore.sql
\\set ON_ERROR_STOP on
BEGIN;
DROP SCHEMA IF EXISTS bookstore CASCADE;
CREATE SCHEMA bookstore;
CREATE TABLE bookstore.publishers (publisher_id integer PRIMARY KEY, name text NOT NULL, country text NOT NULL);
CREATE TABLE bookstore.authors (author_id integer PRIMARY KEY, name text NOT NULL, birth_year integer, country text);
CREATE TABLE bookstore.books (
    book_id integer PRIMARY KEY, title text NOT NULL, author_id integer NOT NULL REFERENCES bookstore.authors,
    publisher_id integer NOT NULL REFERENCES bookstore.publishers, genre text NOT NULL,
    publication_year integer NOT NULL, pages integer NOT NULL, price numeric(6,2) NOT NULL
);
CREATE TABLE bookstore.customers (customer_id integer PRIMARY KEY, name text NOT NULL, city text NOT NULL,
    signup_year integer NOT NULL);
CREATE TABLE bookstore.orders (order_id integer PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES bookstore.customers, order_date date NOT NULL);
CREATE TABLE bookstore.order_items (order_id integer NOT NULL REFERENCES bookstore.orders,
    book_id integer NOT NULL REFERENCES bookstore.books, quantity integer NOT NULL, PRIMARY KEY (order_id, book_id));
CREATE TABLE bookstore.reviews (review_id integer PRIMARY KEY, book_id integer NOT NULL REFERENCES bookstore.books,
    customer_id integer NOT NULL REFERENCES bookstore.customers, rating integer NOT NULL);
"""
FOOTER = """
-- Ο agent συνδέεται με τον ίδιο ρόλο μόνο για ανάγνωση όπως και στο IMDb.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA bookstore TO imdb_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA bookstore TO imdb_reader;
COMMIT;
ANALYZE;
"""


def lit(v):
    return str(v) if isinstance(v, int) else "'" + v.replace("'", "''") + "'"


def questions(data):
    """(ομάδα, ερώτηση, σωστό SQL). Οι οντότητες επιλέγονται έτσι ώστε να υπάρχει απάντηση χωρίς ισοβαθμία."""
    s = "bookstore."
    author = lambda n: f"(SELECT author_id FROM {s}authors WHERE name = '{n}')"  # noqa: E731
    ba = f"{s}books b JOIN {s}authors a ON a.author_id = b.author_id"
    t = [b[1] for b in data["books"]]
    b1, b2, b3, b4, b5, b6, b7, b8 = (t[i] for i in (3, 20, 37, 52, 66, 81, 98, 113))
    buyers = {}
    cust_of = {o: c for o, c, _ in data["orders"]}
    for o, b, _ in data["order_items"]:
        buyers.setdefault(b, set()).add(cust_of[o])
    # ένα ζεύγος βιβλίων με 2-4 κοινούς αγοραστές
    x, y = next((i, j) for i in range(1, 121) for j in range(i + 1, 121)
                if 2 <= len(buyers.get(i, set()) & buyers.get(j, set())) <= 4)
    x, y = t[x - 1], t[y - 1]
    book = lambda n: f"(SELECT book_id FROM {s}books WHERE title = '{n}')"  # noqa: E731
    bought = lambda n: (f"SELECT o.customer_id FROM {s}orders o JOIN {s}order_items i ON i.order_id = o.order_id "  # noqa: E731
                        f"WHERE i.book_id = {book(n)}")
    oi = f"{s}order_items i JOIN {s}books b ON b.book_id = i.book_id"
    c1, c2 = data["customers"][4][1], data["customers"][9][1]
    return [
        ("A", f"Who wrote the book {b1}?", f"SELECT a.name FROM {ba} WHERE b.title = '{b1}'"),
        ("A", f"What year was the book {b2} published?", f"SELECT publication_year FROM {s}books WHERE title = '{b2}'"),
        ("A", f"What is the price of the book {b3}?", f"SELECT price FROM {s}books WHERE title = '{b3}'"),
        ("A", f"How many pages does the book {b4} have?", f"SELECT pages FROM {s}books WHERE title = '{b4}'"),
        ("A", f"What is the genre of the book {b5}?", f"SELECT genre FROM {s}books WHERE title = '{b5}'"),
        ("A", f"Which publisher published the book {b6}?",
         f"SELECT p.name FROM {s}books b JOIN {s}publishers p ON p.publisher_id = b.publisher_id WHERE b.title = '{b6}'"),
        ("A", "Which books did Eleni Marou write?", f"SELECT title FROM {s}books WHERE author_id = {author('Eleni Marou')}"),
        ("A", "How many books did Matteo Bellandi write?",
         f"SELECT COUNT(*) FROM {s}books WHERE author_id = {author('Matteo Bellandi')}"),
        ("A", "In what year was Isla Pemberton born?", f"SELECT birth_year FROM {s}authors WHERE name = 'Isla Pemberton'"),
        ("A", "Which country is Yuki Tanemura from?", f"SELECT country FROM {s}authors WHERE name = 'Yuki Tanemura'"),
        ("A", "How many books were published in 2010?", f"SELECT COUNT(*) FROM {s}books WHERE publication_year = 2010"),
        ("A", "How many Mystery books were published after 2010?",
         f"SELECT COUNT(*) FROM {s}books WHERE genre = 'Mystery' AND publication_year > 2010"),
        ("A", "Which books published in 2015 have more than 300 pages?",
         f"SELECT title FROM {s}books WHERE publication_year = 2015 AND pages > 300"),
        ("A", f"In which city does the customer {c1} live?", f"SELECT city FROM {s}customers WHERE name = '{c1}'"),
        ("A", "How many customers live in Paris?", f"SELECT COUNT(*) FROM {s}customers WHERE city = 'Paris'"),
        ("A", f"How many orders has the customer {c2} placed?",
         f"SELECT COUNT(*) FROM {s}orders WHERE customer_id = (SELECT customer_id FROM {s}customers WHERE name = '{c2}')"),
        ("A", f"How many reviews does the book {b7} have?", f"SELECT COUNT(*) FROM {s}reviews WHERE book_id = {book(b7)}"),
        ("A", f"What is the average review rating of the book {b8}?",
         f"SELECT AVG(rating) FROM {s}reviews WHERE book_id = {book(b8)}"),
        ("A", "List the books Haruto Minase wrote between 2000 and 2012.",
         f"SELECT title FROM {s}books WHERE author_id = {author('Haruto Minase')} AND publication_year BETWEEN 2000 AND 2012"),
        ("A", "Which authors are from Greece?", f"SELECT name FROM {s}authors WHERE country = 'Greece'"),

        ("E", "What are the titles of the 5 most expensive Fantasy books?",
         f"SELECT title FROM {s}books WHERE genre = 'Fantasy' ORDER BY price DESC LIMIT 5"),
        ("E", "What is the average price of the books written by Marcus Delaney?",
         f"SELECT AVG(price) FROM {s}books WHERE author_id = {author('Marcus Delaney')}"),
        ("E", "Which author has written the most books?",
         f"SELECT a.name FROM {ba} GROUP BY a.author_id, a.name ORDER BY COUNT(*) DESC LIMIT 1"),
        ("E", "What is the longest book written by Lucien Moreau?",
         f"SELECT title FROM {s}books WHERE author_id = {author('Lucien Moreau')} ORDER BY pages DESC LIMIT 1"),
        ("E", "What is the average number of pages of History books published after 2005?",
         f"SELECT AVG(pages) FROM {s}books WHERE genre = 'History' AND publication_year > 2005"),
        ("E", "Which publisher has published the most books?",
         f"SELECT p.name FROM {s}books b JOIN {s}publishers p ON p.publisher_id = b.publisher_id "
         f"GROUP BY p.publisher_id, p.name ORDER BY COUNT(*) DESC LIMIT 1"),
        ("E", f"Which customers bought the book {x}?",
         f"SELECT name FROM {s}customers WHERE customer_id IN ({bought(x)})"),
        ("E", "Which book has sold the most copies?",
         f"SELECT b.title FROM {oi} GROUP BY b.book_id, b.title ORDER BY SUM(i.quantity) DESC LIMIT 1"),
        ("E", "How many copies of books written by Edmund Farrow have been sold in total?",
         f"SELECT SUM(i.quantity) FROM {oi} WHERE b.author_id = {author('Edmund Farrow')}"),
        ("E", "Which books written by Clara Whitmore cost more than 25?",
         f"SELECT title FROM {s}books WHERE author_id = {author('Clara Whitmore')} AND price > 25"),
        ("E", "Which genre has the most books?",
         f"SELECT genre FROM {s}books GROUP BY genre ORDER BY COUNT(*) DESC LIMIT 1"),
        ("E", "How many different customers have bought a book written by Joan Hartwell?",
         f"SELECT COUNT(DISTINCT o.customer_id) FROM {oi} JOIN {s}orders o ON o.order_id = i.order_id "
         f"WHERE b.author_id = {author('Joan Hartwell')}"),
        ("E", "Which authors have written both Mystery and Fantasy books?",
         f"SELECT name FROM {s}authors WHERE author_id IN (SELECT author_id FROM {s}books WHERE genre = 'Mystery') "
         f"AND author_id IN (SELECT author_id FROM {s}books WHERE genre = 'Fantasy')"),
        ("E", f"Which customers have bought both {x} and {y}?",
         f"SELECT name FROM {s}customers WHERE customer_id IN ({bought(x)}) AND customer_id IN ({bought(y)})"),
        ("E", "Which customer has placed the most orders?",
         f"SELECT c.name FROM {s}orders o JOIN {s}customers c ON c.customer_id = o.customer_id "
         f"GROUP BY c.customer_id, c.name ORDER BY COUNT(*) DESC LIMIT 1"),
        ("E", "What is the total revenue (price times quantity) from sales of books written by Greta Baumann?",
         f"SELECT SUM(b.price * i.quantity) FROM {oi} WHERE b.author_id = {author('Greta Baumann')}"),
        ("E", "Which book has the highest average review rating among the books with at least 6 reviews?",
         f"SELECT b.title FROM {s}reviews r JOIN {s}books b ON b.book_id = r.book_id GROUP BY b.book_id, b.title "
         f"HAVING COUNT(*) >= 6 ORDER BY AVG(r.rating) DESC LIMIT 1"),
        ("E", "Which authors from the United Kingdom have written a book with more than 600 pages?",
         f"SELECT DISTINCT a.name FROM {ba} WHERE a.country = 'United Kingdom' AND b.pages > 600"),
        ("E", "Which customer has spent the most money in total?",
         f"SELECT c.name FROM {oi} JOIN {s}orders o ON o.order_id = i.order_id JOIN {s}customers c "
         f"ON c.customer_id = o.customer_id GROUP BY c.customer_id, c.name ORDER BY SUM(b.price * i.quantity) DESC LIMIT 1"),
        ("E", "Which authors have written at least 8 books?",
         f"SELECT a.name FROM {ba} GROUP BY a.author_id, a.name HAVING COUNT(*) >= 8"),
    ]


def main():
    data = generate()
    qs = questions(data)
    assert len(qs) == 40
    os.makedirs(OUT, exist_ok=True)

    def write(name, text):
        with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
            f.write(text)

    sql = HEADER
    for table, rows in data.items():
        sql += f"\nINSERT INTO bookstore.{table} VALUES\n" + ",\n".join(
            "(" + ", ".join(lit(v) for v in r) + ")" for r in rows) + ";\n"
    write("bookstore.sql", sql + FOOTER)
    write("questions.txt", "# 40 ερωτήσεις για τη βάση bookstore (tools/build_bookstore.py). A: 1-20 βασικές, E: 21-40 σύνθετες\n"
          + "\n".join(q for _, q, _ in qs) + "\n")
    write("ground_truth.json", json.dumps({str(i): s for i, (_, _, s) in enumerate(qs, 1)}, indent=2, ensure_ascii=False) + "\n")
    write("meta.json", json.dumps({str(i): {"question": q, "group": g} for i, (g, q, _) in enumerate(qs, 1)},
                                  indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
