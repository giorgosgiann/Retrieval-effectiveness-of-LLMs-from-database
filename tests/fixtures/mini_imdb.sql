-- Μικρή συνθετική βάση με το ίδιο σχήμα όπως το imdb του πειράματος.
-- Χρησιμοποιείται μόνο από τα tests (έλεγχος ότι τα 200 ground-truth SQL τρέχουν
-- και έλεγχος του read-only guard). ΔΕΝ περιέχει πραγματικά δεδομένα του IMDb.
DROP SCHEMA IF EXISTS imdb CASCADE;
CREATE SCHEMA imdb;

CREATE TABLE imdb.title_basics (
    tconst text PRIMARY KEY, titletype text, primarytitle text, originaltitle text,
    isadult boolean, startyear integer, endyear integer, runtimeminutes integer, genres text
);
CREATE TABLE imdb.title_ratings (tconst text PRIMARY KEY, averagerating numeric(3,1), numvotes integer);
CREATE TABLE imdb.name_basics (
    nconst text PRIMARY KEY, primaryname text, birthyear integer, deathyear integer,
    primaryprofession text, knownfortitles text
);
CREATE TABLE imdb.title_principals (
    tconst text, ordering integer, nconst text, category text, job text, characters text
);
CREATE TABLE imdb.title_crew (tconst text PRIMARY KEY, directors text, writers text);
CREATE TABLE imdb.title_directors (tconst text, nconst text);
CREATE TABLE imdb.title_writers (tconst text, nconst text);
CREATE TABLE imdb.title_genres (tconst text, genre text);

INSERT INTO imdb.title_basics VALUES
 ('tt0000001', 'movie', 'Pulp Fiction', 'Pulp Fiction', false, 1994, NULL, 154, 'Crime,Drama'),
 ('tt0000002', 'movie', 'Pulp Fiction', 'Pulp Fiction', false, 2005, NULL, 10, 'Short'),
 ('tt0000003', 'movie', 'Django Unchained', 'Django Unchained', false, 2012, NULL, 165, 'Drama,Western'),
 ('tt0000004', 'movie', 'The Good, the Bad and the Ugly', 'Il buono, il brutto, il cattivo', false, 1966, NULL, 178, 'Adventure,Western'),
 ('tt0000005', 'tvSeries', 'Breaking Bad', 'Breaking Bad', false, 2008, 2013, 49, 'Crime,Drama,Thriller'),
 ('tt0000006', 'movie', 'Inception', 'Inception', false, 2010, NULL, 148, 'Action,Adventure,Sci-Fi'),
 ('tt0000007', 'movie', 'Memento', 'Memento', false, 2000, NULL, 113, 'Mystery,Thriller'),
 ('tt0000008', 'movie', 'Interstellar', 'Interstellar', false, 2014, NULL, 169, 'Adventure,Drama,Sci-Fi'),
 ('tt0000009', 'movie', 'Jackie Brown', 'Jackie Brown', false, 1997, NULL, 154, 'Crime,Drama');

INSERT INTO imdb.title_ratings VALUES
 ('tt0000001', 8.9, 2200000), ('tt0000002', 5.1, 12), ('tt0000003', 8.5, 1700000),
 ('tt0000004', 8.8, 850000), ('tt0000005', 9.5, 2100000), ('tt0000006', 8.8, 2600000),
 ('tt0000007', 8.4, 1300000), ('tt0000008', 8.7, 2200000), ('tt0000009', 7.5, 380000);

INSERT INTO imdb.name_basics VALUES
 ('nm0000001', 'Quentin Tarantino', 1963, NULL, 'writer,director,actor', 'tt0000001'),
 ('nm0000002', 'Samuel L. Jackson', 1948, NULL, 'actor,producer', 'tt0000001'),
 ('nm0000003', 'Christopher Nolan', 1970, NULL, 'writer,director,producer', 'tt0000006'),
 ('nm0000004', 'Christopher Nolan', 1980, NULL, 'actor', ''),
 ('nm0000005', 'Uma Thurman', 1970, NULL, 'actress', 'tt0000001'),
 ('nm0000006', 'Ennio Morricone', 1928, 2020, 'composer', 'tt0000004'),
 ('nm0000007', 'Leonardo DiCaprio', 1974, NULL, 'actor,producer', 'tt0000006');

INSERT INTO imdb.title_principals VALUES
 ('tt0000001', 1, 'nm0000002', 'actor', NULL, '["Jules"]'),
 ('tt0000001', 2, 'nm0000005', 'actress', NULL, '["Mia"]'),
 ('tt0000001', 3, 'nm0000001', 'director', NULL, NULL),
 ('tt0000003', 1, 'nm0000002', 'actor', NULL, '["Stephen"]'),
 ('tt0000003', 2, 'nm0000001', 'actor', NULL, '["LeQuint"]'),
 ('tt0000004', 1, 'nm0000006', 'composer', NULL, NULL),
 ('tt0000006', 1, 'nm0000007', 'actor', NULL, '["Cobb"]'),
 ('tt0000009', 1, 'nm0000002', 'actor', NULL, '["Ordell"]');

INSERT INTO imdb.title_directors VALUES
 ('tt0000001', 'nm0000001'), ('tt0000003', 'nm0000001'), ('tt0000009', 'nm0000001'),
 ('tt0000006', 'nm0000003'), ('tt0000007', 'nm0000003'), ('tt0000008', 'nm0000003');
INSERT INTO imdb.title_writers VALUES
 ('tt0000001', 'nm0000001'), ('tt0000003', 'nm0000001'), ('tt0000009', 'nm0000001'),
 ('tt0000006', 'nm0000003'), ('tt0000007', 'nm0000003'), ('tt0000008', 'nm0000003');
INSERT INTO imdb.title_genres
 SELECT tconst, unnest(string_to_array(genres, ',')) FROM imdb.title_basics;
INSERT INTO imdb.title_crew VALUES ('tt0000001', 'nm0000001', 'nm0000001');
