# jobfacts

**The facts a job posting hides.** jobfacts collects AI and data job postings
straight from employers' public job boards and finds the roles someone based in
Switzerland can actually take. For each posting it extracts the facts that
decide this: the German or French requirement, whether the role is on-site,
hybrid or remote, whether remote work from Switzerland is allowed, where the
office is, and the real seniority. Each fact points to the sentence in the
posting that supports it, so any answer can be checked in seconds. When a
posting does not state a fact, jobfacts stores "not stated" and never guesses.

**Status (1 December 2026): Milestone 1 built (daily runs verified 18–24 Nov);
Milestone 2 deployed on AWS Lightsail and load-tested there (outside alerts
remaining).** The collector, extraction, hybrid search, HTTP API, web pages and
scheduled daily update run on a single Linux server behind HTTPS and a password,
and the author uses them for their own job search. It is a personal project, not
a public service. See "Not built yet" below.

## Why

Swiss AI job boards list skills, a seniority level and an estimated salary.
They do not say whether German is required or whether a "remote" role can be
done from Switzerland, and their seniority estimates are often wrong. For
international candidates in Switzerland the language requirement is usually
the first thing to check, and today that means reading every posting.

## Architecture

```mermaid
flowchart LR
    subgraph Daily["Daily pipeline (systemd 06:30 Zurich)"]
        Boards["189 official job boards (9 ATS APIs)"] --> Collect["Collector"]
        Collect --> Rel["Relevance filter (Jev)"]
        Rel --> Extract["Fact extraction (Jev + rules)"]
        Rel --> Embed["Embeddings (mistral-embed)"]
    end

    Extract --> DB[("PostgreSQL 16 + pgvector, nightly pg_dump 03:30")]
    Embed --> DB

    subgraph Serve["Live service (AWS Lightsail, Docker Compose)"]
        DB --> Search["Hybrid search (FTS + pgvector RRF)"]
        Search --> API["FastAPI API & HTML UI (jobfacts serve)"]
        API --> Caddy["Caddy (HTTPS + HTTP Basic)"]
    end

    subgraph CI["GitHub Actions CI"]
        Lint["ruff + ~940 pytest tests (pgvector)"] --> Gate["Encrypted CI accuracy gate"]
    end
```

## What works today

- **Collection.** Reads the official public job-board APIs and feeds of about
  227 employers (228 boards): Greenhouse, Lever, Ashby, SmartRecruiters,
  Recruitee, Workable, Personio, Teamtailor and Workday (sitemap and
  structured data only). Postings go into PostgreSQL; postings that disappear
  are marked closed. Postings of a removed board are closed at the next run.
  On the first server run on 24 November 2026, 169 boards succeeded (8,733 open
  postings; 20 failed, mainly Workday returning HTTP 429 from the AWS IP).
  Each board is committed as it is read, so a crash loses at most one board. See `docs/collector.md`.
- **Relevance filter.** A cheap classifier model scores whether a posting is
  an AI, ML, data or research role from its title and first sentences. The
  threshold (0.2) favours recall: a wrong row costs seconds, a missed job
  costs more.
- **Fact extraction.** Each field has a fixed list of allowed values
  (`docs/fields.md`). The posting is split into numbered sentences and the
  model picks values and supporting sentence numbers, so a quote cannot be
  invented. Deterministic code rules handle what models do badly (year
  thresholds, place names from the official swisstopo register). The
  extractor is Jev (TypeSafe), chosen over DeepSeek and Mistral after
  measuring all three on the same postings: similar accuracy to DeepSeek at
  about a third of the cost.
- **Search.** `jobfacts search` combines PostgreSQL full-text search with
  filters (canton, remote from Switzerland, maximum German level, no
  fixed-term) and groups duplicate postings. `--sort newest` (or `sort=newest`
  on the web pages and the API) orders the same matches by posting date, the
  employer's publication date when there is one. See `docs/search.md`.
- **Search by meaning.** Relevant postings are
  embedded with Mistral `mistral-embed` (first 6,000 characters) into
  pgvector. `jobfacts search` by default fuses the full-text ranking and the
  similarity ranking with reciprocal rank fusion, keeping every filter; it
  falls back to full text when the query cannot be embedded. A posting enters
  the similarity ranking only above a measured similarity floor, so a
  nonsense query returns nothing instead of its 200 nearest postings. `jobfacts daily`
  embeds new and changed postings. Embeddings use OpenRouter (`mistralai/mistral-embed-2312`)
  by default, with Mistral's own API as an optional backup (12 stored postings: cosine similarity
  at least 0.99998 with the stored vectors). See `docs/search.md`.
- **HTTP API and search page.** `jobfacts serve` starts a
  FastAPI service: `/api/search` returns the same results as `jobfacts search
  --json` (with `offset` pagination up to 100 rows per page), `/api/scout`
  exposes scout verdicts and explorer-added boards as JSON, `/` is a server-rendered search page (filters, facts and their
  supporting quotes, no JavaScript), `/search` is a simpler page with only a
  query box, `/health` reports the database state.
  Everything except `/health` sits behind a password (HTTP Basic). It runs on
  one AWS Lightsail instance (Ubuntu 24.04, 1 GB RAM with 2 GB swap) in Docker
  Compose behind Caddy with automatic Let's Encrypt HTTPS (`deploy/pull-db.sh`
  mirrors the server database locally on demand). See `docs/api.md`
  and `docs/deploy.md`.
- **Private places.** An optional git-ignored file (`JOBFACTS_PRIVATE_CONFIG`) adds places and
  boards outside the public scope. Their postings are collected, scored and extracted, flagged
  `private`, and left out of every page, the scout, the health count and the default API;
  `jobfacts search --include-private` and `include_private=1` (password required) return them.
  See `docs/search.md`.
- **Light monitoring.** `jobfacts daily` records each run in a
  `daily_runs` table (status, failed step, the summary numbers, cost), shown at
  `/runs`; `/health` reports the last run; with `JOBFACTS_HEALTHCHECK_URL` set
  it pings an outside dead-man service (start, success, failure). `/runs` and
  `/health` run live on the server; the outside alert services are not
  configured yet. See `docs/monitoring.md`.
- **Accuracy gate for CI.** The held-out labels and the model's
  recorded answers for those 50 postings are stored encrypted in `ci/`; a CI
  step decrypts them with a secret key, re-applies the code rules and fails if
  any of 10 fields loses more than 2 points against `ci/accuracy_baseline.json`.
  It measures changes to the code rules on fixed answers, not model drift, and
  skips when the key is not set (forks). See `docs/gate.md`.
- **Load test.** A Locust test (`loadtest/`, `docs/loadtest.md`)
  runs the production Docker stack on a laptop, limited to 2 CPU threads and
  the compose memory limits, through Caddy over HTTPS, on the real data (about
  2,500 embedded postings; query embeddings cached): p95 310 ms at 25 simulated
  users with 0% errors; at 50 users p95 about 1.0 s (also 0% errors), the
  database CPU is the limit. The same test against the deployed server (1
  December 2026, 2 vCPUs and 1 GB, about 4,500 embedded postings, load sent
  from a laptop over the internet): p95 540 ms at 25 simulated users, about
  2.0 s at 50, 0% errors in both, database CPU again the limit. One run, with
  60-second steps and simulated users; see the limits in the document. The web
  server keeps the last 1,024 query embeddings in memory.
- **Evaluation.** A local labelling web app, reference labels, and an
  accuracy report per field and per posting language (`docs/labelling.md`).
- **Search recall check.** `jobfacts search-eval` replays past job
  applications against the database and reports, for each wanted job, the step
  that would have lost it (employer not collected, not relevant, filtered, ...)
  and the recall. The applications themselves stay private
  (`docs/search.md`).
- **Daily update.** `jobfacts daily` runs the whole update in one command
  (database, migrations, collection, relevance, extraction, embeddings). On the
  server a systemd timer runs it every morning at 06:30 Europe/Zurich, with a
  nightly `pg_dump` backup at 03:30. The first server run on 24 November 2026
  took ~3 minutes (8,733 open postings, 169 boards ok, 0 extraction/embedding
  errors, $0.028; peak memory 236 MiB for `daily` and 180 MiB for PostgreSQL on
  the 1 GB instance).

## Measured accuracy

Held-out set of 50 postings (25 English, 13 German, 12 French), drawn on
18 November 2026 with the prompts and rules already fixed. It excludes the
100-posting test set the rules were tuned on and the first held-out set. No
rule has been changed after looking at this set. Run of 18 November 2026.
The first held-out set (4 November) was replaced because three rules had been
changed from errors seen on it; see `docs/decisions.md`. The `relevant` row is
measured at the search threshold of 0.2, which is set low on purpose to favour
recall, so it counts many false positives as errors.

| field | overall | en | de | fr |
|---|---|---|---|---|
| relevant (AI/data role) | 76% | 72% | 92% | 67% |
| work mode | 92% | 96% | 85% | 92% |
| remote from Switzerland | 90% | 92% | 85% | 92% |
| office canton(s) | 96% | 96% | 100% | 92% |
| office place(s) | 100% | 100% | 100% | 100% |
| German requirement | 98% | 100% | 92% | 100% |
| French requirement | 100% | 100% | 100% | 100% |
| minimum years | 100% | 100% | 100% | 100% |
| title level | 94% | 96% | 100% | 83% |
| contract type | 100% | 100% | 100% | 100% |
| seniority | 98% | 96% | 100% | 100% |

How to read it:

- **The reference labels are model labels checked by a person, not labels
  written from scratch by hand.** For this set two models (GPT-6.2 Sol and
  Claude Opus 5.5) labelled each posting independently. They agreed on 443 of
  450 answers (98.4%); the author decided the other 7. The test set and the
  first held-out set used a majority of three models (GPT-6 Astra, Gemini 4
  Argon, Claude Opus 5.5); in a 12-posting pilot that reference matched the
  author's own hand labels on 95-96% of answers. No independent audit yet.
- **The set is not balanced.** Only 2 of the 13 German postings are AI or
  borderline roles (few were left to draw), and one employer supplies 7 of
  the 50 postings.
- **The set is small.** On 50 postings, 96% has a 95% confidence interval of
  about 87-99%; per language the intervals are wider still.
- **Cost:** about $0.0005 per posting for extraction (Jev).

## Which embedding model? (measured 8 November 2026)

`jobfacts meaning-eval` replays the author's past applications as wanted jobs
against the 2,504 relevant postings, with 14 search phrases fixed before any
model was scored, and counts how many wanted jobs reach the top 20 of at least
one phrase. Three models were compared: Mistral `mistral-embed` and OpenAI
`text-embedding-3-small` (APIs) and Qwen3-Embedding-0.6B (open, run on a CPU).
Mistral with 6,000 characters per posting placed the most wanted jobs, ahead
of full-text search and the other two models; with only the first 800
characters its lead was much smaller. The sample is small (44 jobs), so the
ranking between models is an indication, not a decisive result. Embedding the
pool costs about $0.17 with Mistral at 6,000 characters; the local model was
free but took 55 minutes for 800 characters per posting, so it was not run on
longer texts.

## Not built yet

- A measured scout. The scout (`docs/scout.md`, experimental) judges new postings for one
  private profile with a chat model and shows the verdicts, with quotes, on `/scout` for a yes
  or no. Its explorer is an agent loop (web search, probe a board, add a board) that looks for
  employers missing from the collector and adds their boards after code has read them. The
  code and its tests exist. One first real run was made on 6 December 2026 on a developer
  machine (31 postings judged, five explorations; token counts and what it found are in
  `docs/scout.md`). Since that day it also runs on the deployed server as part of the daily
  run (207 postings judged there by 22 December 2026). No verdict has been checked against a
  label.
- Outside monitoring alerts (healthchecks.io dead-man switch and an uptime
  monitor for `/health` — the code is deployed, the external checks are not
  configured yet).
- PhD and stated-salary fields, salary estimates (Milestone 3).
- Commute time and relisted roles (Milestone 4).

## Run it

Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
docker compose up -d          # PostgreSQL 16 with pgvector on port 5433
uv sync
cp .env.example .env          # then add your API keys (see the file)
uv run jobfacts migrate
uv run jobfacts collect       # about 1.5 minutes
uv run jobfacts relevance
uv run jobfacts extract --extractor jev --for-search
uv run jobfacts search "machine learning" --canton VD --german-max intermediate
```

`uv run jobfacts daily` runs the update steps in order. Collection needs no
API key; `OPENROUTER_API_KEY` alone runs relevance, extraction, embeddings and scout
(with optional `TYPESAFE_API_KEY` as Jev primary and `MISTRAL_API_KEY` as embedding backup).

## Tests and CI

```bash
uv run ruff check . && uv run ruff format --check . && uv run pytest
```

About 1,600 tests (1,642 as of 6 December 2026); the database tests use the compose database and are skipped
locally when it is not running. GitHub Actions runs the same checks, with a
PostgreSQL service, on every push and pull request; there the database tests
fail instead of being skipped. A last step runs the accuracy gate
(`jobfacts gate check`, `docs/gate.md`).

## Design rules

- **Remote from Switzerland** counts only when the posting names Switzerland
  (or Swiss remote) or allows work from anywhere. "Remote in Europe", "EU",
  "EMEA" or "CET time zone" without Switzerland is **unclear**, not allowed:
  many such roles hire only through EU entities.
- **Sources:** only official, documented job-board APIs and feeds whose terms
  allow the use; each source is checked before it is added. No scraping of
  sites that forbid it. The experimental scout can add an employer's board by
  itself, but only on these already-checked job-board systems (never Workday).
- **No guessing:** a fact the posting does not state is stored as "not stated".
- **Evaluation first:** every field has allowed values, a supporting quote and
  labelled test cases before search uses it.

Each design decision, with the alternatives rejected, is in
`docs/decisions.md`.

## Milestones

1. **Collection and the first facts** (done): collector, relevance
   filter, extraction with quotes, labelled postings with an accuracy table,
   command-line search.
2. **A usable service** (deployed and load-tested on the server; outside
   alerts remaining): search by meaning (pgvector), a FastAPI service and a
   simple web page, Docker deployment on one cloud provider, monitoring, an
   accuracy gate in CI, a load test with a stated result.
3. **More facts and salary:** PhD, stated salary, and a
   salary estimate from comparable postings that says "not enough data"
   instead of guessing, with its error measured and published.
4. **Commute and relisted roles:** door-to-door public transport time from
   Swiss open timetable data; linking a new posting to an earlier one for the
   same role.

**Later (not planned yet):**
- A cheaper search query: on the load test the database CPU is the limit, and
  most of a search is the SQL that lists the filtered postings (`docs/loadtest.md`).
- More feed types, each only after a terms check: SAP SuccessFactors (many
  large Swiss employers: insurers, industry, EPFL), JOIN, prospective.ch JSON
  (Swiss federal administration, several universities), Oracle Recruiting
  and HiBob. Career sites readable only as page HTML stay out.
- Keep each posting's original HTML so the labelling page can show real
  formatting. Today only the plain text is stored.
- An MCP server (the standard way for LLM agents to call tools) wrapping the
  search API.
- Language requirements for English and Italian (Milestone 1 extracts German
  and French only).
- Posting language as a search filter or a result column.
- Record wanted jobs that scored below the relevance threshold, as free labels
  for relevance misses.

## Data and licence

- Code: [GNU AGPL-3.0](LICENSE). Anyone may use and change it; anyone running
  a modified version as a public service must publish their changes.
- The posting database and the labelled postings are not published: the
  labels contain quotes from postings.
- `config/swiss_places.csv` is built from the official swisstopo locality
  register, (c) swisstopo, open data redistributed with attribution
  (`scripts/build_places.py` rebuilds it).
- Postings belong to their employers; jobfacts links back to each one.

## Stack

Python 3.12, FastAPI, Jinja2, pydantic, PostgreSQL 16 with pgvector,
psycopg/psycopg_pool with plain SQL migrations, httpx, Docker Compose, Caddy
(HTTPS), AWS Lightsail, systemd timers, Locust, pytest, ruff, uv, and GitHub
Actions. Model/API providers: OpenRouter (default route for `mistral-embed`, scout
`openai/gpt-6-luna`, model comparisons, and Jev backup/direct), TypeSafe (optional direct
primary for Jev), and Mistral (optional direct backup for `mistral-embed`).
