# Scout (experimental)

The scout looks at new postings for one person and says which ones deserve that person's
attention, with the posting sentences that support each verdict. The person then answers yes
or no on a page.

**Status (5 December 2026): the code and its tests exist. It has run end to end only against a
stand-in model server with invented postings, never against real postings or a real model. No
accuracy, cost or usefulness has been measured.** It finds and
judges; it does not browse the web, write applications or submit anything.

It is built in three steps that can be kept or dropped separately:

| Step | What it adds | Depends on |
|---|---|---|
| 1 | gather, triage, storage, `jobfacts scout` commands | nothing new |
| 2 | the `/scout` page with yes / no | step 1 |
| 3 | runs by itself at the end of `jobfacts daily` | step 1 |

## Words used here

- **Chat model (LLM):** a model that reads text and writes text. The scout sends it one posting
  and gets a short verdict back.
- **Provider:** the company whose API runs the model (Anthropic, DeepSeek, OpenRouter, ...).
- **Token:** the unit providers count and bill; roughly three quarters of an English word.
- **Agent:** a program in which the model's answers decide what happens next. Version 1 is
  mostly a fixed pipeline: the order of the steps is written in code and the model only judges.
  That is on purpose: every step can be tested, and the cost is known before the run.
- **Tool:** a function the model may ask the program to run (search, fetch a page, ...).
  Version 1 gives the model no tools.
- **Loop:** repeating a step until a condition holds. Version 1 has two small ones (below).

## Step 1: gather, triage, store

### The goal

For one profile: of the postings first seen in the last few days that pass the profile's hard
filters, which should this person look at, and why?

### The profile (private)

A TOML file outside the repository, named by `JOBFACTS_SCOUT_PROFILE`. It holds a free-text
`summary` of the person, the hard `[filters]` (the same ones as `jobfacts search`) and the
limits of a `[run]`. `config/scout_profile.example.toml` is an invented example. The profile is
sent to the model provider with each posting; it is never stored in the database and never
printed.

### One run, in order

1. **Gather** (code, no model). Run the normal search with the profile's filters, newest first,
   limited to postings first seen in the last `new_days` days. Drop postings that already have a
   verdict for this profile. Keep at most `max_postings`. Duplicate postings of one job count
   once.
2. **Triage** (model). For each posting, send the profile, the facts jobfacts already extracted
   and the posting as numbered lines. The model must answer with a JSON object:
   `{"fit": "strong" | "possible" | "no", "summary": "...", "sentences": ["S004", ...]}`.
3. **Check** (code). The answer is accepted only if `fit` is one of the three values, the
   summary is not empty, and there are one to four sentence ids that exist in what was sent. The
   quotes are copied from the posting by code, so they are verbatim by construction (the same
   design as fact extraction).
4. **Store.** One row per verdict in `scout_items`, one row per run in `scout_runs`
   (migration `011_scout.sql`). A posting the model failed on is not stored, so the next run
   tries it again.

### The two loops (and how they stop)

- **Over postings:** judge the next candidate until none is left or the run's token budget
  (`max_tokens`) is reached. The budget is checked before each posting, so a run can pass it by
  at most one posting. Three errors in a row also end the run (a provider that is down would
  otherwise be asked about every posting); the next run tries again.
- **Repair, per posting:** if the answer is not valid, the model is told why and asked once
  more. A second invalid answer is an error for that posting.

### When a posting is judged again

A verdict belongs to (posting, posting text, profile summary + prompt version). A posting is
judged again when its text changes or when the profile summary or the prompt changes. Changing
only the filters does not judge anything again.

### Limits that keep the cost known

- at most `max_postings` postings per run (default 20);
- at most 12,000 characters of each posting are sent, and at most 500 tokens are asked back;
- the run stops when input plus output tokens reach `max_tokens` (default 300,000).

Cost is reported in tokens, not in a currency: prices differ per provider and change.

### Choosing the provider

Every provider is called through the same interface (the OpenAI chat format, which Anthropic,
DeepSeek and OpenRouter all accept), so changing provider means changing an environment
variable, not code.

| Variable | Meaning |
|---|---|
| `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY` | the first one that is set is used, in this order |
| `JOBFACTS_SCOUT_PROVIDER` | force one: `anthropic`, `deepseek`, `openrouter` or `custom` |
| `JOBFACTS_SCOUT_MODEL` | use another model than the provider's default |
| `JOBFACTS_SCOUT_BASE_URL`, `JOBFACTS_SCOUT_API_KEY` | with `custom`: any other OpenAI-compatible endpoint |

Anthropic describes its OpenAI-compatible endpoint as meant for testing and comparing models,
not as its full API: prompt caching (a discount on a repeated prompt start) is not available
through it. If the scout stays on Anthropic, moving that provider to the native API is the
first cost improvement.

### Commands

```bash
uv run jobfacts scout run --dry-run   # which postings would be judged; no model, no key, no writes
uv run jobfacts scout run             # judge them and store the verdicts
uv run jobfacts scout show            # open strong / possible verdicts as a table
```

### What is sent where

The profile summary and the posting text go to the chosen provider. Postings are public; the
profile is personal, so keep it short and leave out anything that should not leave the machine.

## Step 2: the `/scout` page

`GET /scout` (behind the same password as the rest) lists the verdicts in four groups: to
decide (strong first), yes, no, and "not a fit" (folded). Each shows the verdict, the model's
sentence, the quotes and a link to the posting. Yes, No and Undo are small forms that post to
`POST /scout/{id}`; the page has no JavaScript.

This is the first page that changes data, so it checks where a request comes from. A browser
sends the saved password along with a form posted from any other site, which would let another
page press the buttons (cross-site request forgery). The server therefore refuses a POST whose
`Sec-Fetch-Site` or `Origin` header shows it came from elsewhere.

The yes / no answers are the start of an evaluation: after some weeks, the share of "strong"
verdicts answered yes is the scout's measured precision.

## Step 3: part of the daily run

`jobfacts daily` gets a last step, `scout`. Without `JOBFACTS_SCOUT_PROFILE` it prints that the
scout is off. With it, it runs one scout run. Like the embedding step, it never fails the daily
run: a missing key, an unreadable profile or a provider error prints a warning and is recorded
in the run's warnings.

On the server the profile lives in a `private/` folder in the repository folder, mounted
read-only into the containers; `private/` is git-ignored and kept out of the image. Create the
folder yourself before the first start (`mkdir private`): if it is missing, Docker creates it
as root and you could not write the profile into it.

```
# server .env
ANTHROPIC_API_KEY=...
JOBFACTS_SCOUT_PROFILE=/app/private/scout_profile.toml
```

After changing `.env` or the compose file, recreate the containers (`deploy/update.sh`, or
`deploy/dc up -d`), so that the web app and the daily job see the new folder and variables.

## Not built

- Exploration on the open web and proposing new employer boards (the first step that would be
  a real agent loop with tools).
- Application drafts, and anything that submits.
- A gap log (what the scout could not find, as input for improving jobfacts).
- A measured result of any kind.
