-- Postings kept out of the website, the default API and the scout (docs/search.md, "Private
-- places"). Set by `jobfacts daily` / `jobfacts collect`; existing rows are public.
ALTER TABLE postings ADD COLUMN IF NOT EXISTS private boolean NOT NULL DEFAULT false;
