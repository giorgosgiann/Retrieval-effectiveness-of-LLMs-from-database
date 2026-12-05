-- Ρόλος ΜΟΝΟ ΓΙΑ ΑΝΑΓΝΩΣΗ για τον agent.
-- Τρέξε το μία φορά ως διαχειριστής της βάσης (π.χ. postgres):
--   psql -d imdb -v pw="'ένας_κωδικός'" -f sql/create_readonly_role.sql
-- και μετά τρέξε το πείραμα με:  export PGUSER=imdb_reader PGPASSWORD=ένας_κωδικός
--
-- Έτσι η ασφάλεια δεν εξαρτάται από το regex ή από ρυθμίσεις της συνεδρίας: ακόμα κι αν το LLM
-- γράψει INSERT/UPDATE/DELETE ή αλλάξει το default_transaction_read_only, η βάση θα το αρνηθεί.

CREATE ROLE imdb_reader LOGIN PASSWORD :pw NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;

GRANT CONNECT ON DATABASE imdb TO imdb_reader;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;          -- κανείς δεν δημιουργεί πίνακες στο public
REVOKE TEMPORARY ON DATABASE imdb FROM PUBLIC;       -- ούτε προσωρινούς πίνακες

GRANT USAGE ON SCHEMA imdb TO imdb_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA imdb TO imdb_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA imdb GRANT SELECT ON TABLES TO imdb_reader;

ALTER ROLE imdb_reader SET default_transaction_read_only = on;
ALTER ROLE imdb_reader SET statement_timeout = '30s';
