-- Κενό σχήμα imdb για το tools/analyze_errors.py, όταν δεν υπάρχει η πραγματική βάση. Δεν περιέχει δεδομένα.
-- Κάθε SQL των CSV που είχε εκτελεστεί κανονικά στην πραγματική βάση περνά και από αυτό το σχήμα.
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

CREATE TABLE imdb.title_akas (titleid text, ordering integer, title text, region text, language text, types text, attributes text, isoriginaltitle boolean);
CREATE TABLE imdb.title_episode (tconst text, parenttconst text, seasonnumber integer, episodenumber integer);
CREATE TABLE imdb.name_professions (nconst text, profession text);
