# Design decisions

One entry per decision: what, why, and which alternatives were rejected.
Newest at the bottom.

## 2026-11-02: Fixed allowed values for every extracted field
- **What:** each field takes one value from a closed list (see `fields.md`).
- **Why:** answers can be compared exactly with hand labels, so accuracy is a
  number; output can be validated against a schema; search filters need
  fixed values.
- **Rejected:** free-text answers (no exact accuracy, no reliable filters).

## 2026-11-02: Every value carries an exact quote from the posting
- **What:** the model returns the sentence(s) that support each value; code
  checks the quote appears verbatim in the posting.
- **Why:** the owner can check any answer in seconds (also in German, which
  the owner reads at B1), and an invented quote is caught automatically.
- **Rejected:** values without evidence (unverifiable); paraphrased evidence
  (cannot be checked by code).

## 2026-11-02: "not stated" instead of defaults
- **What:** a missing fact is `not_stated` / `not_mentioned`, never a default.
- **Why:** the old job-search labels used "no level means mid", which mixes
  what the posting says with what was assumed. Keeping them apart lets search
  show "check first" honestly and keeps accuracy meaningful.

## 2026-11-02: Location split into three fields
- **What:** `work_mode`, `office_locations`, `remote_from_switzerland`
  instead of one `location` value.
- **Why:** each is a separate search filter and gets its own accuracy number,
  so errors are traced to the exact question the model gets wrong.
- **Rejected:** one combined value (as in the job-search logbook): mixes
  three questions, and multi-location postings do not fit one value.

## 2026-11-02: Strict remote-from-Switzerland rule
- **What:** `allowed` only when Switzerland is named or "anywhere in the
  world"; "Europe/EU/EMEA/CET" is `unclear`.
- **Why:** many "remote Europe" roles hire only through EU entities, and
  Switzerland is not in the EU. A false "allowed" wastes an application.

## 2026-11-02: Language levels, including "level not stated" and "either"
- **What:** `german` and `french` each take `required_fluent`,
  `required_intermediate`, `required_level_not_stated`, `either_required`,
  `nice_to_have` or `not_mentioned`.
- **Why:** the owner's blocker is C1 German. "German required" without a
  level could be B1 or C2, so it must not be merged with fluent.
  "German or French" is a real requirement that would disappear if both were
  marked `nice_to_have`.
- **Rejected:** a yes/no "German required" field (loses the level);
  inferring a requirement from the posting's language (that is a guess;
  posting language is stored separately, measured by code).
- **Deferred:** English and Italian (recorded under "Later").

## 2026-11-02: Seniority from years first, then title
- **What:** stated years decide (0-1 junior, 2-4 mid, 5+ senior); otherwise
  the title; otherwise `not_stated`. Staff/principal/lead/head-of titles are
  always `staff_principal`.
- **Why:** titles inflate ("Senior" with 2 years); years are the more
  concrete requirement. Staff level is about scope, which years do not show.
- **Rejected:** title only (the problem swissaijob.ch has); a separate
  `manager` value (not needed for the owner's search yet).

## 2026-11-02: Quotes as chosen sentences
- **What:** code numbers the posting's sentences; the model answers with
  sentence numbers; code copies the text.
- **Why:** quotes are verbatim by construction, and it works for models that
  cannot generate text (Jev).
- **Rejected:** model-written quotes as the main design (they can be
  invented; still accepted from LLMs, with a verbatim check).

## 2026-11-02: Fixed location list and salary brackets
- **What:** office locations come from a fixed list of cantons and cities;
  salaries (Milestone 3) will be chosen from brackets, not free numbers.
- **Why:** turns open extraction into choices, which can be scored exactly
  and suits classifier models such as Jev, which are weak with numbers.

## 2026-11-02: Seniority read as years plus title level
- **What:** the model picks `min_years` and `title_level`; code applies
  "years win" and the staff/principal exception.
- **Why:** the rule lives in tested code, not in the prompt; models are
  weaker at arithmetic and thresholds than at reading.

## 2026-11-02: Compare Jev, DeepSeek and other cheap models in Milestone 1
- **What:** run the same 100 labelled postings through Jev (TypeSafe), a
  DeepSeek model and at least one other cheap LLM; compare accuracy per
  field and language, cost and speed.
- **Why:** Jev is far cheaper and faster but weaker outside English by its
  own docs; only measurement on our labels shows whether it is good enough.
  Running all models costs cents.
- **Rejected:** choosing one model up front.

## 2026-11-02: Compare embedding models on search results (Milestone 2)
- **What:** compare at least one API model (Mistral, OpenAI) and one open
  model (e.g. BGE-M3, Qwen3-Embedding) on the labelled real searches; pick
  the best. On a tie, prefer Mistral (European provider, key available).
- **Why:** search quality is measured like extraction quality, not assumed.

## 2026-11-02: Database access with psycopg and plain SQL migrations
- **What:** psycopg 3 with hand-written SQL; schema changes are numbered SQL
  files in `migrations/`, applied in order by a small runner that records
  which ones ran.
- **Why:** the project is meant to show SQL skills; every query is visible
  and explainable. Small enough that an ORM adds little.
- **Rejected:** SQLAlchemy + Alembic (more machinery to learn and explain
  for a handful of tables; can be adopted later if the schema grows).

## 2026-11-02: A posting is closed only after a successful board read
- **What:** a posting missing from a board's response is marked closed only
  if that board was read without error in the same run.
- **Why:** a failed or empty request must not close every posting of an
  employer.
- **Also:** an empty response from a board with open postings counts as a
  failed read. Trade-off: if an employer truly closes every role, those
  postings stay open until it posts again.

## 2026-11-02: Personio and Teamtailor added; JOIN, SuccessFactors, Homerun not
- **What:** Personio (documented XML feed, no credentials) and Teamtailor
  (documented public RSS feed) are collected. JOIN (only by reading page
  HTML), SuccessFactors (official API needs credentials) and Homerun (feed
  without stated terms) are not. job-room.ch has no public reading API.
- **Why:** official feeds only; reading page HTML is scraping.

## 2026-11-02: Extraction design as built
- **What:** one field spec in code generates both Jev questions and the LLM
  prompt; every model answers with sentence ids (title = T, location = L);
  invalid LLM output gets one retry, then is stored as an error, never as a
  value; Jev options list `not_stated` first.
- **Why:** one source of truth; quotes exact for every model; Jev leans to
  the first option, so the bias goes towards "not stated", not a guess.
- **Models compared:** Jev 1.14.0, DeepSeek V4.1 Flash (non-thinking),
  Mistral Small 2603 via OpenRouter.

## 2026-11-02: Test set of 100, with non-AI German postings reported apart
- **What:** ~50 application descriptions + ~50 collected postings; German
  = all ~7 German AI postings + ~20 other Swiss German postings (max 3 per
  employer), reported as a separate group. Full text snapshot kept in
  `data/private/` so results stay reproducible.
- **Why:** language wording does not depend on the role type; 7 postings
  alone give a meaningless German accuracy (each one moves it 14 points).
- **Rejected:** waiting weeks for German AI postings to accumulate.

## 2026-11-02: Pre-fill labels with the majority of three models
- **What:** first 30 postings blind; after that, each field is pre-filled
  with the value 2 or 3 models agree on, without saying which model; no
  pre-fill when all three differ. Labels also mark relevance.
- **Why:** pre-filling from one model would anchor the owner towards it and
  inflate that model's measured accuracy. The blind 30 measure how much
  pre-filling shifts labels at all.
- **Rejected:** pre-fill from Jev only (cheapest, but biased comparison).

## 2026-11-02: Workday read through sitemap + JSON-LD only
- **What:** Workday career sites are read through their sitemap and the
  schema.org `JobPosting` data on each posting page, which they publish for
  search engines. Opt-in per employer, `robots.txt` obeyed, at most 1
  request per second per host, only new or changed pages, and a URL
  pre-filter for Swiss or remote postings.
- **Why:** big Swiss pharma and bank employers are only on Workday; this is
  the one route meant for machines. Evidence in `notes/workday_terms.md`.
- **Rejected:** the `/wday/cxs/` JSON endpoint (undocumented, no
  permission); stays in the owner's private tool only.

## 2026-11-02: Keep `not_stated` first in Jev options
- **What:** measured on the 100 test postings: reversing or shuffling the
  option order changes 0-3% of Jev answers per field, with no direction
  towards or away from `not_stated`.
- **Why:** the documented first-option bias is not measurable here, so the
  original order stays.

## 2026-11-02: Office location as canton first, place second
- **What:** the model picks the canton(s) with an office (26 cantons +
  outside Switzerland; none = not stated) with evidence; code then finds the
  places inside those cantons in swisstopo's official locality register
  (`config/swiss_places.csv`, ~5,900 places, (c) swisstopo, open data that
  may be redistributed with attribution).
- **Why:** 26 options always fit one Jev question set; the canton removes
  most name ambiguity (Baden AG, Rapperswil SG/BE); search filters are
  regional; the official register finds villages a hand-made list missed
  (Ibach, Netstal, Grancia). Accuracy is measured at canton level first.
- **Rejected:** a model choice over communes (Bern and Vaud have ~300 each,
  over Jev's 255-option limit); the hand-made list of ~255 places.

## 2026-11-02: Command-line search
- **What:** PostgreSQL full-text search (`simple` configuration, title
  weighted above description, GIN index) over open, relevant board
  postings, using each posting's latest Jev extraction. Language filters
  are "the most I accept" (`--german-max none|intermediate|fluent`);
  "required, level not stated" is hidden below fluent unless asked.
  `--canton` and `--remote` combine with OR ("here, or remote from
  Switzerland"); all other filters combine with AND. `--json` for other
  programs.
- **Why:** `simple` works the same for EN/DE/FR (no stemming, so "model"
  does not match "models"; meaning-based search comes in Milestone 2).
  OR between canton and remote matches how the owner looks for roles.
- **Rejected:** one language-specific stemmer (would mangle the other two).

## 2026-11-03: New watchlist employers: API boards only
- **What:** of 23 employers added to the private watchlist, only Exa and
  Deepgram (Ashby) are collected now. prospective.ch, Oracle Recruiting and
  HiBob are listed under README "Later", each pending a terms check. ITU
  (SuccessFactors, API needs credentials) and the sources read as page HTML
  (universities, research institutes, SRG SSR, small company sites) are not
  collected.
- **Why:** the "official feeds only, no page HTML" rule stays; Milestone 1
  scope does not grow.
- **Rejected:** relaxing the rule for public institutions with permissive
  robots.txt (harder to defend once the repository is public).

## 2026-11-03: Labelling page shows postings as a document
- **What:** the labelling page rebuilds paragraphs, headings and bullet
  lists from the stored plain text and the sentence offsets. Sentences stay
  clickable spans, and their numbers show on hover or when marked. The old
  view with one row per sentence stays available behind a key.
- **Why:** the line view was hard to read. Sentence ids, the unit of
  evidence shared with the extractors, don't change, so labels are unaffected.
- **Rejected for now:** keeping the original HTML for real formatting. It
  needs a new column and a re-collect, and it would change the text the test
  set is built on (listed under README "Later").

## 2026-11-03: German postings labelled by three models, checked from quotes
- **What:** the owner labels English and French on the labelling page (it
  now serves only `en,fr`; the 30 blind postings are the first 30 served).
  The 26 German test postings are labelled independently by Opus 5.5 (Claude
  Code subagent), GPT-6 Astra and Gemini 4 Argon
  (both through the pi command-line agent). Each gives value, sentence ids and an English
  translation of those sentences. All agree: accepted, ~20% spot-checked.
  Two agree: owner reviews from quote + translation. All differ: owner
  decides or the field is "uncertain" and not scored.
- **Why:** the owner's German is not enough to label full postings, but is
  enough to check a short quote with a translation. Three model families
  catch errors that two agreeing models would share. None of the three is
  an extractor under test (Jev, DeepSeek, Mistral), so no model grades
  itself. Labels record the labellers and whether the owner checked them;
  German accuracy is reported separately as model-labelled ("silver").
- **Rejected:** Opus alone (no check on its mistakes); two models with a
  third only as tie-breaker (misses errors the two share; at 26 postings
  the full third run costs almost nothing); owner labelling German alone.

## 2026-11-03: Add contract_type
- **What:** a new extraction field `contract_type` with `permanent`,
  `fixed_term` and `not_stated` (nothing assumed; an internship is not taken
  to be fixed-term). Same rules as the other fields: one allowed value, a
  supporting sentence unless `not_stated`.
- **Why:** the owner filters out fixed-term roles. It is cheapest to add now,
  before labelling starts: the labelling page, the extractors and the report
  all read the field list from the spec. The one early label (posting order
  0) has no value; it counts as unlabelled for this field.
- **Rejected:** adding it later (the 100 test postings would have to be
  labelled again, and the three extractors rerun after labels exist).

## 2026-11-03: Reference labels by three-model majority
- **What:** the reference labels of the 100-posting test set are the
  majority of three model labellers: GPT-6 Astra (pi), Gemini 4 Argon
  (OpenRouter) and Claude Opus 5.5. The owner reviews only the keys where
  all three differ, plus a random audit of 30 unanimous answers (fixed
  seed) to measure the error rate of the reference. The owner's own labels
  (about 7-10 postings) stay as a human comparison, and `evaluate` scores
  against the model reference by default (`--reference owner` keeps the old
  mode). Rules were tightened first (worldwide beats a country list;
  "Founding" is not a level; ranges take the lower end; planned offices
  do not count; "very good" = fluent; BI roles not relevant).
- **Why:** in a pilot of 12 postings the three models agreed on 97% of the
  answers and matched the owner's labels on 95-96%; the two misses they
  shared were an owner mislabel and an open rule question. Owner time is
  the scarce resource, and the audit shows how much the reference can be
  trusted instead of assuming it.
- **Rejected:** the owner labels all 100 by hand (slow, and error-prone:
  one of the pilot disagreements was the owner's own mistake); one model
  only (no error signal at all); two models (more owner review for little
  gain: every disagreement would need the owner, and two models cannot
  outvote each other).

## 2026-11-03: "Manager" is a level only when it is a rank
- **What:** `title_level = staff_principal` for "Manager" used as a rank
  (plain "Manager", "Manager, X", "Engineering Manager"). A function title
  (Sales, Key Account, Application, Project, Programmatic Advertising
  Manager) is `not_stated`. Added after the labelling runs, so the five
  affected test postings are fixed in the review decisions.
- **Why:** in sales and project roles "Manager" names the job, not a
  position above senior; treating it as a rank would let those roles pass a
  seniority filter they do not belong to.
- **Rejected:** every "Manager" title as `staff_principal` (the earlier rule).

## 2026-11-03: Jev extracts postings for search
- **What:** Jev (jev-1.14.0) is the extraction model for search.
- **Why:** against the three-model reference (100 postings) Jev and DeepSeek
  tie on average (~95%; German 93.8 vs 93.6, French 97.5 vs 97.0). Jev is
  better on work mode (German 26/26 vs 21/26) and remote; DeepSeek on
  title level (mostly English: 98% vs 85%) and office cantons. Jev costs a
  third as much ($0.0004 vs $0.0013 per posting), is about 6x faster, and
  its quotes are chosen sentences by construction, so they cannot be
  invented.
- **Rejected:** DeepSeek (no clear accuracy gain for 3x the cost); a mix
  per field (best numbers, but two extractors to run and maintain);
  Mistral (clearly worse: ~80% on German postings).

## 2026-11-03: Page look inspired by SBB, built only from openly licensed parts
- **What:** web pages take their style from the SBB design system (clean
  Swiss layout, one red accent, strict grid) but use a free font. Allowed
  as-is: Lyne components (MIT), Lyne design tokens (ISC), SBB icons and
  pictograms (Apache-2.0), keeping their licence notices. Not used: the SBB
  font (served from SBB's CDN with no licence), the SBB logo, the station
  clock, or any icon that shows SBB's own brand marks.
  Applies to the Milestone 2 search page (the labelling page stays as it
  is). Plain HTML and CSS with the tokens and icons; Lyne components not
  used.
- **Why:** the repository may become public; a page that looks like an SBB
  product could read as an official SBB tool, and code licences do not
  grant trademark rights (Apache-2.0 section 6 says so explicitly).
- **Rejected:** the full SBB look (font and brand not licensed for others);
  Lyne components (more polished, but add a JavaScript dependency and are
  harder to explain than plain HTML and CSS); restyling the labelling page
  now (not in the current milestone).

## 2026-11-03: Connect to the owner's job_watch as an extra source
- **What:** the owner's `job_watch.py` (a separate private tool) calls
  `jobfacts search "" --json` in this folder as a subprocess and treats the
  results as one more source. Both sources stay on; each output row says who
  found it (watch / jobfacts / both), and a comparison section lists what
  only one of them found and what jobfacts' filters dropped. job_watch
  applies the filters itself (German fluent and fixed-term dropped; location
  by job_watch's own region rules) so the comparison is fair.
- **Why:** jobfacts covers only the employer job-board APIs; job_watch also
  covers career sites, Swiss boards and aggregators, and owns the "seen"
  ledger and the applied-roles filter. Running both for a week measures
  whether jobfacts finds the same roles and filters them better (the
  Milestone 1 test). No jobfacts code moves into that tool.
- **Rejected:** replacing job_watch's board polling now (loses the
  comparison); copying jobfacts code into that tool; filtering German and
  location inside jobfacts (only-watch rows would look like misses).

## 2026-11-03: Extraction rule fixes (wording plus three code rules)
- **What:** (1) Jev wording: a remote-worker country or region ("Remote - United
  States", "Remote (Europe)") is not an office; office cities next to "remote"
  are no region for `remote_from_switzerland`, and a Swiss office or employer
  alone does not make it `allowed`; `title_level` reads the title line only and
  names the non-levels (Postdoc, Member of Technical/Product Staff, Research
  Staff, plain Researcher, Expert, Resident, "Experienced ...", Group Product
  Manager); Partner is `staff_principal`; a bracketed level counts;
  `min_years` 0 only when no experience at all is needed. (2) Code rules after
  Jev (`extract/rules.py`): `title_level` is kept only if the title contains a
  keyword for that level (`seniority` follows from the corrected level); a canton
  the model picked is dropped unless `canton_hints()` finds a place in it
  (hinted cantons are never added); `remote_from_switzerland` is
  `not_applicable` unless `work_mode` is `remote`.
- **Why:** errors found in the 100-posting test set were mostly the model
  reading the description for the title, or inventing a canton from a country
  line; code can check both exactly, which wording cannot.
- **Rejected:** tuning the canton probability threshold (fits the test set, no
  new information); adding hinted cantons the model missed (hints include
  customers and history); a title-level keyword list that also fills in levels
  (would guess where the title is silent).

## 2026-11-03: Relevance wording, threshold 0.4 and a title list
- **What:** the relevance question (wording "W1") judges the role's own tasks, not
  the employer's business: sales, customer success, support, recruiting,
  marketing, design, operations, finance, billing, legal and data-centre roles do
  not count even at an AI company; web scraping and analytics engineering count
  as data engineering. Owner decisions: product managers of AI/ML products and
  solutions architects / forward-deployed engineers on AI products are
  relevant; SQL and statistical data analysts count, market-insight,
  revenue-planning and BI analysts do not. Threshold 0.5 -> 0.4. A title list
  (`extract/rules.py: title_excluded`) scores plainly non-technical titles 0
  without a model call: always for sales, recruiting/talent acquisition,
  designer, technician, customer success, "not seeing the right opportunity";
  only when the title names no engineer/scientist/researcher/developer/architect/SWE/ML/AI
  for insights, billing, payroll and partnerships. Title only, never the
  description (a "payroll partner" contract note hit a Data Engineer). Each
  relevance row stores a version (question, model, threshold, title rules), so a
  change re-scores everything once.
- **Why:** the old question accepted about 1,700 postings, many of them
  non-technical roles at AI companies (support, design, data-centre technicians,
  insight analysts). The wording removes most; the list removes what is still left
  by plain title words.
- **Rejected:** only raising the threshold (it drops good roles first, since the
  false positives score 0.5-0.7 like true ones); copying job_watch's title regexes
  (they also exclude product managers and solutions roles, which the owner wants).

## 2026-11-04: Held-out rule questions (Swisscom home office, rank titles, language check)
- **What:** (1) "in one of our offices in Switzerland or in home office" is
  `remote` with `remote_from_switzerland` = `allowed`: the worker chooses. (2) A
  German or French value is kept only if the posting names that language
  somewhere (in English, German or French, or "national languages"); otherwise
  code sets `not_mentioned`. (3) Co-founder, CEO and "Senior Manager" are rank
  words for `staff_principal`, and code now applies the existing rule "a
  staff/principal/lead/head-of title always gives `staff_principal`" even when
  the model chose a lower level or none. Gender tags such as "(m/w/d)" are
  removed first, because their slash looked like a range ("Senior Manager ...
  (m/w/d)" became `senior`). (4) Apprenticeships stay under the general rule:
  `fixed_term` only when a length is stated.
- **Why:** on the 50-posting held-out set, the 3 Swisscom postings
  (the sentence appears in about half of Swisscom's ~58 open postings)
  split GPT and Gemini (hybrid) from Opus and Jev (remote). Jev invented
  `nice_to_have` for a language the posting never names in 3 postings, once
  quoting "Home office: up to two days per week". The code before this change only vetoed
  levels, so it could not correct a missed rank.
- **Rejected:** checking only the quoted sentence for the language name
  (correct answers sometimes come without a quote, e.g. "Maîtrise du
  français"); reading the posting's own language as a requirement (against
  "no guessing"; the posting language is already a separate value); filling in
  any level the title names when the model says `not_stated` (only the rank level
  is forced, since the rules already say a rank title always wins).

## 2026-11-04: Group duplicate postings in search
- **What:** search shows one row per job: same employer + same title after
  normalising (gender tags, case, spaces). The best-ranked matching posting is
  shown; the others are listed as `duplicates`. Relevance and extraction stay per
  posting; no schema change.
- **Why:** 857 of ~5,600 open postings repeated another posting of the same
  employer (one copy per city), and one board's repeated ads were most of the
  noise when testing a lower relevance threshold.
- **Rejected:** requiring identical text too (catches 544 of 857; per-city
  variants stay); extracting one posting per group (location facts differ per
  city); marking duplicates in the database (more moving parts for a display
  problem).

## 2026-11-04: Relevance threshold 0.4 -> 0.2 (recall first); threshold changes are free
- **What:** postings with relevance probability >= 0.2 count as relevant. The
  threshold is no longer part of the relevance version: the stored probability does
  not depend on it, so a new threshold only recomputes the `relevant` flag in the
  database (`store.refresh_relevance_flags`, run by `jobfacts relevance` and
  `daily`) instead of re-scoring every posting (~5,600 calls, ~$1.10).
- **Why:** owner priority is recall: a wrong row costs seconds, a missed job is
  never seen. On 149 labelled postings recall goes 95/98 -> 97/98; search grows
  from 417 to 506 jobs (~90 more, about 12-16 plausibly relevant by title), then
  roughly 1-2 extra jobs a day. The three labelled misses share a pattern
  (consulting / methodology / compliance roles with data and AI content, scored
  0.16-0.28), so a lower threshold fixes a consistent blind spot. An independent
  second opinion (Fable subagent) reached the same choice.
- **Rejected:** 0.3 (adds 30 jobs, recovers no labelled miss); 0.22 (same labelled
  recall with 11 fewer jobs, but fitted to one posting; three misses cannot
  separate 0.2 from 0.22); 0.15 (48 more jobs for one more labelled hit; can be
  tried later for free). Main risk: noise makes real roles easier to skim past.

## 2026-11-04: Jev through OpenRouter as a backup
- **What:** when a call to TypeSafe's Jev API fails for any reason, the same call
  goes to OpenRouter's decisions endpoint (`typesafe/jev-1.14`, served by
  TypeSafe). After 3 consecutive TypeSafe failures, the rest of the run uses
  OpenRouter directly. Answers are stored as normal Jev results; the extraction
  details record `route: openrouter`, and `daily` reports how many calls the
  backup served.
- **Why:** a quota or outage at TypeSafe would otherwise leave every new posting
  with an error row. Checked 4 Nov: OpenRouter takes the SDK's exact request body
  and returns the same answers, token counts and price for the same posting, so
  no second model has to be evaluated.
- **Rejected:** DeepSeek or Gemini as backup (a different model needs its own
  accuracy check, and search would mix models); switching only on quota errors
  (TypeSafe's quota signal is not documented: 402, 403 or 429).

## 2026-11-05: SwissDevJobs rejected; only data a site openly allows
- **What:** SwissDevJobs (swissdevjobs.ch) is not a source. It was built and run
  once on 5 Nov, then removed with its data. Sources stay limited to official,
  documented job-board APIs and feeds whose terms allow the use.
- **Why:** SwissDevJobs has no official API; its website's own JSON
  (`/api/jobsLight`) is undocumented. Its robots.txt allows bots to read it, but
  robots.txt grants no right to reuse the data, and no terms of service were
  found. If the project ever turned commercial, it would compete with the site's
  business (paid job posts), which Swiss unfair-competition law (UWG Art. 5 lit. c,
  taking over another's work by technical reproduction) makes risky. A private-only
  exception would have to be removed again before publishing.
- **Rejected:** private use until the site answers an email (the owner preferred
  a clean rule over an exception); leaving it to the owner's private `job_watch`
  only is the owner's own choice outside this project.

## 2026-11-05: Public repository now, notes private, CI pulled forward
- **What:** the repository goes public on GitHub (`jobfacts`, AGPL-3.0) before
  Milestone 1 is finished. The agent working files (`AGENTS.md`, `HANDOFF.md`,
  `notes/`) move to a separate private repository and are removed from the
  public history (history rewritten once before the first push; commit dates
  kept, author email set to the GitHub no-reply address). A GitHub Actions
  workflow runs ruff and the full test suite, database tests included, on every
  push and pull request.
- **Why:** the work should be visible while it happens, not only after a
  write-up. The working files name private folders and files of the owner's
  job search. CI is cheap now (one workflow file) and checks every change.
- **Rejected:** staying private until Milestone 1 ends (the earlier plan);
  publishing the history as it was (old versions of the working files would
  stay readable); one squashed commit (loses the real history); adding the
  accuracy gate to CI now (it needs the private labels; Milestone 2).

## 2026-11-05: Search recall measured by replaying past applications
- **What:** `jobfacts search-eval` treats the owner's past applications as the
  jobs they wanted and replays each one against the database: it finds the
  posting (job id from the link, else company and title) and reports the first
  step that would have lost it (employer not collected, posting not collected,
  not relevant, outside the extraction scope, not extracted, dropped by a
  filter) or `found`. Recall is reported within scope (Swiss or remote
  postings) and for all wanted jobs at covered employers; jobs at employers we
  do not read, and applications from before collection started, are counted
  apart. Fuzzy titles need the same level words (senior, staff, ...) and a
  0.9 ratio; postings closed before the application or first seen more than
  30 days after it do not match; duplicates are judged by the posting search
  shows.
- **Why:** it measures recall on real wanted jobs with no labelling work, and
  shows where jobs are lost. First result: the search keeps almost every
  wanted job within scope; most misses are employers we do not read yet.
- **Rejected:** writing 10-15 searches and marking ~30 results each by hand
  (owner time; gives precision too, which applications cannot); waiting a week
  of daily use (the replay gives the same answer now). Precision is not
  measured yet.

## 2026-11-05: Remote lists without Switzerland stay "not allowed"
- **What:** no change to `remote_from_switzerland`. A remote posting whose
  places or countries leave out Switzerland ("Remote - United States",
  "Remote / London, UK / Cambridge, UK") stays `not_allowed` and is filtered out.
- **Why:** the recall replay found one wanted job lost this way. Making such
  lists `unclear` would add about 147 of 590 search results (+25%), mostly
  US-only remote roles, to catch it.
- **Rejected:** every list without Switzerland -> `unclear` (+147 results);
  only office-place lists like the one above -> `unclear` (narrow, but the
  owner preferred no change).

## 2026-11-08: A foreign country in a location field vetoes the place
- **What:** `mentions_switzerland`, `canton_hints` and `find_places` (location
  field only) ignore a place of a multi-place string ("A / B", "A; B", "A | B")
  that names a foreign country and not Switzerland, even when a word of it is a
  Swiss place ("Monte Carlo, Monaco", "Chateauneuf sur Isere, France"). One
  Swiss place keeps the whole string Swiss. Country names come from
  `config/swiss_locations.toml` (English, German, French, Italian); an ISO code
  counts only as the last comma part and never when it is also a canton code.
- **Why:** 46 stored postings (Workday 26, SmartRecruiters 20) were treated
  as Swiss through a name clash; 8 were relevant, and the 7 already extracted
  all said `outside_switzerland`, so no search result changed.
- **Rejected:** vetoing on any foreign country word in the string (a Greenhouse
  list "Geneva, London, Singapore" has Singapore as a city); letting ISO codes
  veto (FR, GE, AG, SG, BE, LU ... are canton codes too).
- **Also:** Workday titles and places are HTML-decoded (`R&amp;I` -> `R&I`);
  `scripts/repair_html_entities.py` repaired 90 stored rows.

## 2026-11-08: Search by meaning: pgvector, three models compared, hybrid with RRF
- **What:** postings get an embedding (a vector of numbers whose direction
  stands for the meaning of the text) stored in PostgreSQL with pgvector
  (`posting_embeddings`, one row per posting and model, with a hash of the
  embedded text so a changed posting is embedded again). `jobfacts search
  --mode words|meaning|hybrid`: meaning ranks by cosine similarity; hybrid
  fuses the full-text list and the meaning list with reciprocal rank fusion
  (RRF: a posting scores the sum of 1 / (60 + position) over the lists it
  appears in; best 200 of each list). `jobfacts meaning-eval` replays the owner's past
  applications as wanted jobs and scores `words`, `meaning:<model>` and
  `hybrid:<model>` for Mistral `mistral-embed`, OpenAI
  `text-embedding-3-small` and `Qwen3-Embedding-0.6B` (local, CPU).
- **Why:** full-text search needs the query's exact words, so a phrase like
  "evaluation engineer for LLMs" misses "Research Engineer (Evals)". The
  three models cover a cheap API, the big-provider API and a free local
  model; on a tie Mistral is preferred. RRF needs only positions, so a text
  rank and a similarity need no common scale, and it keeps the exact-word
  hits that meaning search can bury. Postgres already holds the data, so
  filters (canton, German level, ...) apply inside the same SQL.
- **Character budget:** the comparison first ran at 800 characters of title
  + description for all three models. Qwen on this CPU ran 50-120 tokens a
  second (the whole pool took 55 minutes at 800 characters); the 6000
  characters first planned would have taken about 7 hours, so the budget was
  lowered for all three to keep that first comparison fair. It tests only
  the first paragraph: a model that profits from long texts was not tested.
  The API models cost cents, so they now embed 6000 characters and Qwen
  stays at 800 (`embed.CHAR_BUDGETS`; `--char-budget` overrides). Each stored
  vector records the budget it used, and `meaning-eval` prints the budgets and
  warns about mixed ones. Rerun at the per-model budgets (44 wanted jobs, 27
  within scope): share of wanted jobs in the top 20 of at least one phrase,
  full text 34%, hybrid Mistral 59% (Wilson 95% 44-72%), meaning Mistral 57%,
  hybrid OpenAI 48%, meaning OpenAI 39%, Qwen (800) 30-32%; within the top 50,
  hybrid Mistral 80% vs full text 48%. Mistral gained most from the longer
  text (hybrid 48% -> 59% at top 20).
- **Model chosen: Mistral `mistral-embed`, hybrid search by default** (agent,
  8 Nov 2026, under the owner's rule "on a tie, Mistral"): best point
  estimate at both budgets; intervals overlap with OpenAI, and the tie rule
  points to Mistral anyway. Hybrid rather than meaning only: equal or better
  recall at 20 and it keeps exact-word hits (company names, tools).
- **No HNSW index for now:** 2,504 vectors are scanned exactly in
  milliseconds, and an approximate index combined with the search filters
  can silently drop matching postings (the index returns its nearest
  candidates first, the filters remove some, fewer results come back). An
  index is added only if the Milestone 2 load test shows the vector scan as
  the bottleneck.
- **Stale vectors, default mode:** each vector also records the posting's
  `content_hash`; a pool posting with no vector or an older hash is "stale",
  and `jobfacts search` warns about it. `jobfacts daily` embeds new and
  changed postings with the default model (Mistral; it only warns if the key
  or API fails). `jobfacts search` now defaults to `hybrid` with Mistral and
  falls back to `words` with a warning when the query cannot be embedded, so
  tools that call `jobfacts search --json` keep working offline.
- **Rejected:** a typed vector column and an HNSW index now (dimensions
  differ by model: 1024, 1536; the pool is 2,504 postings, so an exact scan
  is fast; see "No HNSW index for now" above); dropping the local
  model for speed (it is the free option, which is the point of testing it);
  fusing by adding raw scores (text rank and cosine similarity are on
  different scales); filtering in meaning mode by a similarity cut-off (no
  principled value; the ranking is the product).
- **Result:** see `data/private/reports/meaning_eval_2026-11-08.md` (800
  characters) and `meaning_eval_2026-11-08_long.md` (per-model budgets);
  private, they name postings. Summary in `docs/search.md`.

## 2026-11-08: HTTP API and private search page: FastAPI, server-rendered HTML, HTTP Basic
- **What:** `jobfacts serve` runs a FastAPI app: `GET /health` (open), `GET /api/search`
  (JSON) and `GET /` (search page), all but `/health` behind HTTP Basic with one password from
  `JOBFACTS_WEB_PASSWORD` (compared in constant time; the server refuses to start without it
  unless `--no-auth` is given on a loopback address). The page is plain Jinja2 HTML and one
  CSS file with a content-security policy that allows only the server itself, so it needs no
  JavaScript, no CDN and no web fonts. The CSS takes its colours, spacing and type scale from
  the Lyne design tokens (ISC, `NOTICE`); no SBB font, logo or icons. The CLI and the API both
  run `search.prepare` and `search.execute` (`search.run` is the two in a row), so the filters
  and the fallback rules live in one place. Database connections come from a small
  `psycopg_pool.ConnectionPool`; the query is embedded before a connection is borrowed.
- **Why:** a private tool for one user needs a password, not accounts; HTTP Basic is built
  into every browser and needs no login page, sessions or cookies. Server-rendered HTML is
  enough for a form and a result list, is easy to explain, and has a small attack surface
  (autoescaping, http/https links only). A pool gives the later load test a realistic
  connection setup. One shared search function means the API cannot drift from the CLI that
  the owner's other tool calls.
- **Rejected:** a JavaScript front end (more code and tooling, no feature needed it); login
  page with sessions or OAuth (more moving parts for one user); the generated `/docs` page
  (loads scripts from a CDN, which the policy forbids); one connection per request (slower and
  not what a real deployment does); showing the embedding error text in warnings (could leak
  internals; the full error goes to the server log instead).
- **Open:** Basic authentication is clear text without TLS, so a deployment beyond localhost
  needs HTTPS in front; there is no limit on password guesses.

## 2026-11-08: Deployment on one AWS Lightsail instance with Docker Compose
- **What:** one Lightsail Ubuntu 24.04 instance in Frankfurt (Lightsail has no
  Zurich region), IPv4 plan with 1 GB RAM (7 USD/month on the official pricing
  page, 8 Nov 2026) plus a 2 GB swap file. Docker Compose runs PostgreSQL with
  pgvector (no published port), the app, and Caddy, a reverse proxy (a server
  that receives the public HTTPS traffic and passes it to the app) that gets
  TLS certificates from Let's Encrypt by itself. Without a domain the name is
  `<ip-with-dashes>.sslip.io`, a free DNS service that maps the name to the IP.
  A systemd timer runs `jobfacts daily` at 06:30 Swiss time as a separate
  compose service, with `JOBFACTS_NO_DB_START=1` so it never tries to start
  Docker from inside a container; a second timer writes a nightly `pg_dump`
  and keeps 7. `push-db.sh` moves the local database to the server once;
  afterwards only the server collects. `/health` is public on purpose (for an
  outside uptime check); the rest stays behind HTTP Basic over HTTPS.
- **Why:** the owner set a maximum of 10 EUR a month and wanted a provider
  that is recognisable on a CV. Lightsail is AWS, bundles disk, transfer and
  the IPv4 address in one fixed price, and fits the budget; the whole system
  needs about 230 MB of memory at idle (measured locally), so 1 GB with swap
  is enough. One machine with Compose is the same setup as development, which
  keeps it simple to explain and to debug.
- **Rejected:** EC2 with separate disk and IPv4 charges (more parts, about
  the same cost or more); a managed database such as RDS or Cloud SQL (alone
  above the budget); Google Cloud's free e2-micro (US regions only); Hetzner
  (cheapest per GB of RAM but less known on a CV); the IPv6-only Lightsail
  plan (sslip.io and many clients still need IPv4); Kubernetes (far too much
  for one service).

## 2026-11-08: Light monitoring: a health endpoint, a dead-man ping, a table of runs

- **Decided:** three small pieces. `/health` stays public and cheap, and an outside uptime
  monitor watches it. `jobfacts daily` pings an outside dead-man service
  (healthchecks.io-style URL in `JOBFACTS_HEALTHCHECK_URL`): `/start` at the beginning, the
  summary on success, `/fail` with the step name on failure. Every run is a row in the table
  `daily_runs` (started, finished, status, failed step, the numbers of the summary, cost,
  warnings), shown at `/runs` behind the password. A ping that fails only prints a warning;
  with no variable nothing is sent.
- **Why:** the owner wants to learn about a broken daily run without opening the server, and a
  run that never starts leaves no trace on the server itself, so the alert has to come from
  outside. The table answers "what did the last runs do and what did they cost" without
  reading logs. `/health` keeps its status code independent of the daily run on purpose: the
  uptime monitor answers "is the server up", the dead-man switch answers "did the job run".
- **Rejected:** Prometheus and Grafana (two more services for one 1 GB machine, and an
  alerting setup to maintain); a systemd `OnFailure=` e-mail (needs a mail setup on the
  server, and says nothing when the machine or the timer is down); alerting from inside the
  daily run only (a run that never starts sends nothing); a paid monitoring product (against
  the 10 EUR budget); failing `/health` when the last run failed (an uptime alert about the
  job would hide whether the server itself is up).

## 2026-11-08: Accuracy gate in CI from encrypted labels and recorded answers

- **Decided:** the held-out labels and Jev's raw answers for the 50 held-out postings
  are stored encrypted (Fernet) in `ci/holdout_bundle.enc`; the key is the GitHub
  secret `JOBFACTS_GATE_KEY`. A CI step (`jobfacts gate check`) decrypts the bundle,
  re-applies the current code rules to the recorded answers (no model call), scores
  each field with the held-out report's own functions and fails if any field is more
  than 2 points below `ci/accuracy_baseline.json` (numbers only). The bundle holds
  the question hash and the check refuses a bundle recorded for other questions;
  `EXTRACTION_CODE_VERSION` is outside that hash because it is what the gate tests.
  `relevant` is not covered (separate relevance call).
- **Why:** the project's value is the accuracy figures, and the code rules are what
  changes most often; a rule edit that fixes one posting can break three others
  without any unit test noticing. Fixed answers make the check free, quick (seconds)
  and deterministic, which a gate needs: Jev gave different answers on 3 of 450
  answers in identical runs, so a live run could fail with no code change.
- **Limits:** it does not see model drift, only code-rule changes; on 50 postings one
  posting is 2 points, so the 2-point threshold allows one changed posting.
- **Rejected:** plain labels in the repository (the repository is public and the
  postings and labels are private by rule); calling the model in CI (costs money on
  every push, needs the API keys as secrets in a public repository's workflow, and
  is not deterministic, so the gate would fail at random); a private self-hosted
  runner holding the data (a machine to keep running and secure for one check, and it
  is not reproducible by anyone reading the repository).

## 2026-11-16: A simple search page next to the filter page
- **What:** `/search` shows one query box and the results. It accepts only
  `query`, searches exactly the text shown in the box, and links to `/` (the
  filter page) for filters and for more than 20 results.
- **Why:** most searches start as a few words; the filter form is the second
  step, not the first. Both pages call the same search function, so they
  cannot disagree.
- **Rejected:** hiding the filters on `/` behind a toggle (needs JavaScript or
  a second form state); accepting filter parameters on `/search` (two pages
  doing the same job).

## 2026-11-16: One test at a time on the shared test schema (advisory lock)
- **What:** the database test fixture takes a PostgreSQL advisory lock (a
  named lock that sessions agree on; it guards no table by itself) before it
  drops and recreates the test schema, and holds it until the test ends.
- **Why:** every test recreates the schema `test_jobfacts`, and the
  connection's search path ends in `public` because the pgvector type lives
  there. When two pytest processes overlapped, one dropped the schema in the
  middle of the other's test, whose statements then landed in the real tables
  in `public`. This happened once on 8 November and left invented rows in the
  local database. With the lock a second process waits its turn.
- **Rejected:** a schema per process (several tests open second connections
  to the schema by name); taking `public` off the search path (the migrations
  name the `vector` type without a schema).

## 2026-11-16: A similarity floor on the meaning list, and the hybrid count reworded
- **What:** a posting enters the meaning list only if its cosine similarity to
  the query is at least a per-model floor (0.70 for `mistral-embed`; other
  models have none until measured). In hybrid mode the count is now called
  candidates ("Showing the 20 closest of 182 candidates.", "12 results.");
  the JSON field `total` keeps its name.
- **Why:** the meaning list always returned its nearest 200, so a nonsense
  query still gave about 180 results. Measured on 47 past applications, 14
  search phrases and 8 nonsense queries: at 0.70 recall@20 stays at 24 of 47
  (recall@50 36 -> 35) and nonsense queries go from about 180 results to none
  or only the word matches. The floor does not shrink the count for real
  queries (median about 180), so the number cannot be read as "matches"; that
  is why it is worded as candidates.
- **Rejected:** a higher floor (0.74), which drops recall@20 to 20; a floor
  relative to the best hit, which lost found jobs before it helped; renaming
  `total` (another program reads it).

## 2026-11-16: Postings of an employer removed from the list are closed
- **What:** when an employer is no longer in `config/employers.toml`, the next
  collection run closes its open board postings and counts them as closed.
- **Why:** a removed employer was only marked inactive and never read again,
  so nothing could close its postings and they stayed in search for ever. A
  board that is not read cannot show that a posting is still open.
- **Rejected:** hiding inactive employers in the search query (the postings
  would still count as open everywhere else); deleting the postings (loses
  history, and listing the employer again could not reopen them).

## 2026-11-18: Second held-out set, labelled by two models
- **What:** a new held-out set of 50 postings replaces the first one
  (`select-holdout --force --seed 20261118 --exclude <first set>`), and its
  reference labels come from two models, GPT-6.2 Sol and Claude Opus 5.5
  (`silver combine --panel gpt,opus`): where both agree that value is taken,
  where they disagree the owner decides. The CI gate was re-recorded on it.
- **Why:** three rules had been changed from errors seen on the first set, so
  its numbers were optimistic; a held-out set is only honest while nobody has
  tuned on it. The new draw excludes the test set and the first held-out set
  (ids and other locations of the same job). Two labellers were enough here:
  they agreed on 443 of 450 answers (98.4%), which left 7 for the owner. On
  the 19 postings a third model (Gemini 4 Carbon) had finished, it disagreed
  with an agreeing pair once in about 170 answers and would have been outvoted.
- **Rejected:** keeping the first set with a caveat (the numbers stay
  optimistic); a third labeller as on the earlier sets (Gemini 4 Carbon took
  about two minutes and $0.10 per posting, twice the estimate, for answers
  that would change at most the 7 disagreements); the stronger GPT-6.2 Astra
  (about four times the price of Sol; Sol was the odd one out in 4 of the 5
  three-way disagreements seen, so its disagreements go to the owner
  instead).

## 2026-11-24: Workday boards run serially with one shared pace and stop at the first 429
- **What:** Workday boards now run one by one after the parallel pool
  (`fetch.serial = True`), share one global 1 request/second `RateLimiter`
  across all Workday hosts, never retry HTTP 429, and stop Workday for the
  rest of the run on the first 429 (remaining Workday boards are recorded as
  skipped without closing postings; HTTP 403 still stops only that board).
- **Why:** starting 16 November 2026, 16 of 18 Workday boards failed per run
  with HTTP 429. Reading six Workday hosts in parallel with only a per-host
  limiter plus 429 retries hit Workday's shared edge rate limit across
  tenants. With mostly unchanged sitemaps, reading ~19 boards serially at
  1 req/s adds roughly 40 seconds per daily run.
- **Rejected:** retrying 429 with longer backoff (keeps hammering a tripped
  edge limit); keeping per-host limiters across threads (different Workday
  hosts still burst together); dropping Workday (loses major Swiss
  employers).

## 2026-12-01: Sort search results by posting date, as an option
- **What:** `jobfacts search --sort newest` (also `sort=newest` in the API and on the
  web pages) orders the same matches by posting date, newest first. The posting date is
  `LEAST(COALESCE(posted_at, first_seen_at), first_seen_at)`: the employer's publication date,
  the first-seen date when it is missing, never later than first seen. The default stays
  `relevance`, whose ties now go to the posting date instead of the first-seen date. In hybrid
  mode the two candidate lists are still chosen by relevance; only the fused candidates are then
  reordered. Results show `posted`; `first_seen` and `--new-days` are unchanged.
- **Why:** the first-seen date is wrong for postings that already existed when a board was added:
  they all look new on the day of the first collection. The employer's own date is the better
  answer to "what was published recently". Relevance stays the default because with a query the
  best match matters more than the date. Choosing the candidates by relevance keeps the set of
  results the same with both orders and keeps the 200-per-list cut meaningful.
- **Rejected:** using the first-seen date only (the wrong date for old postings on a new board);
  making `newest` the default with a query (buries the best match); ordering by the raw
  `posted_at` without the cap (a future or bumped date would put a posting first for ever).

## 2026-12-01: OpenRouter as a backup route for Mistral embeddings
- **What:** when a Mistral embedding call still fails after its retries, for any reason, the same
  texts go to OpenRouter (`mistralai/mistral-embed-2312`, through the OpenAI-compatible endpoint).
  After 3 calls in a row that failed on Mistral, that embedder object no longer calls it, so in
  the web app it lasts until the app restarts. The route is on when `OPENROUTER_API_KEY` is set;
  without `MISTRAL_API_KEY` OpenRouter is the only route. Stored vectors, the model id
  `mistral-embed` in the database and the similarity floor do not change. `daily` and
  `jobfacts embed` report how many calls the backup served.
- **Why:** on 1 December Mistral's own API started answering HTTP 402 (no subscription), so
  search fell back to words and the daily run embedded nothing. OpenRouter serves the same model
  at the same list price ($0.10 per million tokens). Measured on 12 stored postings (the same
  6,000 characters): the cosine similarity between the stored Mistral vector and the OpenRouter
  vector was at least 0.99998 for all 12, and 5 of the 12 were identical.
- **Rejected:** re-embedding everything with another model (costs a new evaluation and the old
  vectors would no longer match); making OpenRouter the only route (a second provider is only
  useful if the first one stays the default); switching only on 402 (any failure after the
  retries goes to the backup, as with the Jev backup).

## 2026-12-05: Scout version 1 is a fixed pipeline, not a free agent (experimental)
- **What:** for one private profile, code gathers the new postings that pass the profile's hard
  filters; a chat model gives each a fit verdict (`strong`, `possible`, `no`) with one to four
  sentence ids; code checks the answer and copies the quotes; the owner answers yes or no on
  `/scout`. The model gets no tools and does not choose the next step. Limits per run: number
  of postings, characters per posting, and a token budget. See `docs/scout.md`.
- **Why:** the steps are testable without a model, the cost of a run is bounded before it
  starts, and a verdict can be checked in seconds against its quotes. The yes / no answers give
  a way to measure the scout before it is given more freedom.
- **Rejected:** starting with a model that searches and browses on its own (cost and results
  cannot be bounded or measured yet); model-written quotes (they can be invented); storing the
  profile in the database or the repository (it is personal).

## 2026-12-05: One chat interface for every scout provider
- **What:** the scout calls Anthropic, DeepSeek, OpenRouter or any other endpoint through the
  OpenAI chat format; the provider is chosen by which API key is set, or by
  `JOBFACTS_SCOUT_PROVIDER`. The answer is asked for as JSON in the prompt and validated by
  code, not through a provider's own JSON mode.
- **Why:** switching provider is then a change of environment variables. JSON modes differ:
  Anthropic's OpenAI-compatible endpoint rejects `response_format: json_object` and, on recent
  models, a temperature below 1 (its documentation, read 5 December 2026), so the common
  ground is "ask in the prompt, validate, ask once more".
- **Rejected:** Anthropic's native API only (prompt caching would be available, but the provider
  could not be switched by a key); a separate client per provider (more code for the same call).

## 2026-12-05: The scout's explorer adds employer boards by itself (experimental)
- **What:** an agent loop (a chat model with three tools: web search, probe a board, add a
  board) looks for employers missing from the collector. A board is added without asking the
  owner when code has read it in the same run, it has at least one Swiss posting and at most
  2,000 postings, and the run and total limits are not reached. Added boards live in the table
  `scout_boards`, which the collector reads after `config/employers.toml`; the owner can remove
  one on `/scout`, and a removed board is not added again. Only the job-board systems already
  supported are used, and never Workday.
- **Why:** the owner asked for initiative: finding sources he would not search himself, with
  little effort. Approval before each board would turn the scout back into a list of chores.
  The risk of a wrong board is small and reversible (some extra postings, removed with one
  button), and every claim of the model is checked by code before it has an effect.
- **Rejected:** a waiting list that needs approval (the recommended option; the owner chose
  autonomy); letting the model edit `config/employers.toml` (the file is part of the public
  repository and of the image); reading arbitrary career pages (terms are unchecked, and it is
  scraping); adding Workday sites automatically (opt-in per employer after a terms check).

## 2026-12-06: The scout's form posts are checked with `Sec-Fetch-Site` first, then `Origin`
- **What:** a POST on `/scout` is accepted when the browser sends `Sec-Fetch-Site: same-origin`;
  any other value is refused; only without that header is `Origin` compared with the host.
- **Why:** the pages send `Referrer-Policy: no-referrer`, and under it browsers send
  `Origin: null` even with a same-site form post, so a check on `Origin` alone refused the
  page's own buttons. A page's scripts cannot set `Sec-Fetch-Site`. Found in a code review:
  the tests had posted an `Origin` that no browser sends.
- **Rejected:** relaxing the referrer policy to `same-origin` (it would also work, but the
  strictest policy can stay as it is); a hidden token in each form (more code and state for
  a single-user page behind a password).

## 2026-12-06: The scout's probe follows no redirects; the daily collector still does
- **What:** the probe treats a redirect as "board not read" and sends at most 25 requests per
  board; SmartRecruiters is probed from its list pages only. The collector is unchanged.
- **Why:** a board id from a model must not lead to a request to some other address, and a
  probe must not cost thousands of requests before its size check. A board that redirects can
  still be added by hand after a look.
- **Rejected:** a fixed list of allowed hosts for the daily collector too (stricter, but
  employers' own career domains may redirect legitimately; it needs a measurement over the
  current boards first).

## 2026-12-06: Missing token counts are estimated, not counted as zero
- **What:** when a provider reports no usage (or 0 for text that is not empty), the scout
  counts 1 token per 3 characters of the text sent and received, rounded up, in the triage and
  in the explorer.
- **Why:** the token budget is the limit on cost; counting a missing number as zero made the
  budget void for exactly the providers one knows least about. The estimate is on the high
  side, so a run stops early rather than late.
- **Rejected:** stopping the run when usage is missing (a provider switch would then need a
  code change); a tokenizer library (one more dependency, and it differs per model anyway).

## 2026-12-06: The explorer may add an employer again after it was deleted from the file
- **What:** only boards removed on `/scout` are blocked for good. An employer deleted from
  `config/employers.toml` can be added again when its board passes the probe.
- **Why:** every employer removed from the file so far was removed because its board stopped
  answering (or is on Workday, which the explorer never touches). A dead board fails the
  probe, and a board that works again is worth having back.
- **Rejected:** blocking every board that was ever in the file (it would also block boards
  that come back to life).

## 2026-12-06: The scout's reply limits leave room for the model's thinking
- **What:** one triage reply may be 2,000 tokens long (was 500) and one explorer reply 4,000
  (was 1,000), although a verdict is only about 150 tokens.
- **Why:** the default model thinks before it answers, and the provider counts the thinking
  under the same limit. In the first real run, 4 of 10 postings came back with the JSON cut
  off at 500 (all four got "possible" at the higher limit, so the failures hit the postings
  worth a look), and an exploration stopped at its ninth step.
  At 2,000 none of the same 10 failed, and the run used fewer tokens because nothing was asked
  twice. The run's token budget stays the limit on cost.
- **Rejected:** switching thinking off (measured on the same 10 postings: 1 failed and 4
  needed a second attempt; the switch also differs per provider); keeping 500 and counting on
  the repair attempt (the second reply is cut in the same way).

## 2026-12-06: The explorer probes only board ids that code read out of a search result
- **What:** the model searches the job-board systems with `site:` queries; code reads the
  system and board id out of each result's address; with web search on, `probe_board` refuses
  any other id. Without web search nothing changes (the model works from memory).
- **Why:** in a real run the model probed 40 ids it had typed itself and 33 did not exist.
  An id taken from an address of the job-board system is a board that exists (22 of 23 in
  the next run). It also removes one thing the model could get wrong.
- **Rejected:** only telling the model not to guess (a prompt is not a check); a fixed list
  of queries run by code with no model (cheaper and repeatable, but the model's part, choosing
  which boards fit the profile from titles, is the part worth keeping).

## 2026-12-08: OpenRouter as the default provider (TypeSafe kept first while credits last)
- **What:** one key (`OPENROUTER_API_KEY`) now runs every model step by default:
  - **Embeddings:** OpenRouter (`mistralai/mistral-embed-2312`) is primary; `MISTRAL_API_KEY`
    stays supported as an automatic backup (or sole route if no OpenRouter key is set). The stored
    model id (`mistral-embed`) and similarity floor (`0.70`) are unchanged.
  - **Jev:** `TYPESAFE_API_KEY` stays primary while credits last (with OpenRouter as automatic
    backup), and when `TYPESAFE_API_KEY` is unset `make_client()` runs directly on OpenRouter
    (with 2 retries on 408/429/5xx/network errors, matching `TypeSafeClient`).
  - **Scout:** `OPENROUTER_API_KEY` moves first in provider auto-detection, with default model
    `openai/gpt-6-luna` and no extra `temperature` parameter (reasoning models on OpenRouter
    such as `openai/gpt-6-luna` and `anthropic/claude-haiku-5.5` do not accept `temperature`).
- **Why:** maintaining separate billing and keys across Mistral, Anthropic and TypeSafe adds
  friction; Mistral returned HTTP 402 from 1 December, causing 3 wasted retries per process
  restart before the circuit breaker tripped. Keeping `TYPESAFE_API_KEY` first lets remaining
  TypeSafe credits drain naturally before OpenRouter takes over seamlessly.
- **Rejected:** dropping direct-provider fallback altogether (keeping TypeSafe/Mistral keys as
  optional routes costs a few lines and hedges OpenRouter's alpha decisions endpoint); keeping
  `mistralai/mistral-small-2603` as OpenRouter's scout default (more expensive than both
  `openai/gpt-6-luna` and `anthropic/claude-haiku-5.5` at $0.15/$0.60 vs $0.10/$0.50 per million
  tokens).

## 2026-12-08: Keep Jev 1.14 over GPT-6 Luna Decisions (measured on 100 test postings)
- **What:** `typesafe/jev-1.14` stays the relevance and extraction model after a head-to-head
  test against `openai/gpt-6-luna-decisions` through OpenRouter `/api/alpha/decisions` on the
  100-posting test set (identical questions and `EXTRACTION_CODE_VERSION = 4` rules; private
  report `data/private/reports/decisions_eval_2026-12-08.md`).
- **Why:**
  - **Cost:** Jev cost $0.0460 ($0.00046/posting, 1.10M input tokens at $0.042/M) vs Luna
    $0.1324 ($0.00132/posting, 1.32M input tokens at $0.10/M) — **2.9x cheaper**.
  - **Speed:** Jev p50 257 ms / p95 465 ms vs Luna p50 555 ms / p95 1,066 ms — **~2.2x faster**.
  - **Reliability:** Luna returned `{"type": "refusal"}` on 4 of 100 normal postings during
    relevance scoring (0 refusals for Jev).
  - **Accuracy:** overall 10-field micro accuracy 99% for Jev vs 97% for Luna (on the test set
    Jev's wording was tuned on). Nine fields were within 0-2 points; `remote_from_switzerland`
    was 98% for Jev vs 88% for Luna (in 9 of 10 misses Luna picked `not_stated`). Relevance
    calibration (Brier 0.0371 vs 0.0389) slightly favoured Luna on the 96 non-refused postings,
    but the 4 refusals rule it out as a drop-in replacement.
- **Rejected:** switching extraction or relevance to `openai/gpt-6-luna-decisions`.

## 2026-12-10: Offset pagination on `/api/search`, `GET /api/scout`, and `deploy/pull-db.sh`
- **What:** Added `offset` pagination to `search.Filters` and `/api/search` (keeping `MAX_LIMIT = 100`), exposed `/scout` data as `GET /api/scout` JSON, and added `deploy/pull-db.sh` to copy the server PostgreSQL database down to the local compose stack on demand.
- **Why:** Clients reading the whole relevant pool from the live server (which runs `jobfacts daily` and the scout each morning) need more than 100 results plus scout verdicts and explorer-added boards, without running a second local daily pipeline. Keeping `MAX_LIMIT = 100` and paging with `offset` bounds per-request work and memory on the 1 GB Lightsail instance; `pull-db.sh` snapshots the server's `db` container read-only without interrupting the live app when local evaluation or debugging needs current data.
- **Rejected:** raising `MAX_LIMIT` on `/api/search` to 5,000 (risks large single-request memory/CPU spikes on the 1 GB host); querying the server database directly over SSH from external tools instead of exposing `/api/scout` over the authenticated HTTP API.

## 2026-12-18: Private places, kept out of every page and default answer
- **What:** an optional private file (`JOBFACTS_PRIVATE_CONFIG`, TOML, git-ignored `private/`
  folder) lists `places` and extra `[[employer]]` boards. Postings found through it, and postings
  that name a place without passing the public Swiss-or-remote test, get
  `postings.private = true` (migration 013). They are collected, scored and extracted like any
  other posting, but `search.build` leaves them out unless `Filters.include_private` is set, so
  the pages, the scout, the health count and the default API never show them. `jobfacts search
  --include-private` and `GET /api/search?include_private=1` (password required) return them
  with `"private": true`.
- **Why:** the same pipeline can then serve places outside the public scope without a second
  deployment or a second database. Enforcing the rule in the one query builder (every mode, the
  evidence query, the stale-data counts) beats checking each page, and a flag column survives
  restarts and file changes.
- **Rules that follow:** without the variable nothing changes. With it set, a missing or invalid
  file is an error for the step that reads it, before that step changes anything. A private
  employer keeps only the postings whose location names a place (whole words, case and accents
  ignored); the "empty answer" guard looks at what the board returned, before that filter. When
  the same board (compared without case) is also public, the public entry wins. The flag fails
  closed: `true` becomes `false` only for a posting that is publicly eligible at an employer that
  is not private. The API refuses `include_private` with 403 on a server without a password; the
  HTML pages treat it as an unknown parameter.
- **Rejected:** a separate database or schema (two things to migrate and back up); filtering in
  the page templates (one forgotten page would leak); storing the places in the database (the
  file is the only copy, so removing it removes them).
