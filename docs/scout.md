# Scout (experimental)

The scout looks at new postings for one person and says which ones deserve that person's
attention, with the posting sentences that support each verdict. The person then answers yes
or no on a page.

**Status (22 December 2026): the code and its tests exist, and the findings of a code review
are fixed. One first real run was made on a developer machine (below): 31 real postings
judged by a real model, five explorations with real web searches and real boards. It showed
that everything runs end to end and what it costs in tokens, and it found two limits that
were too low. Since 6 December 2026 the scout also runs on the deployed server as part of the
daily run (207 postings judged there by 22 December). Whether the verdicts are right has not
been measured: no posting has been labelled.** It finds, judges and (step 4) adds employer boards; it does not write applications or submit anything.

### The first real run (6 December 2026)

Model: Claude Haiku 5.5 through OpenRouter. Postings: a copy of a development database.

| What | Result |
|---|---|
| Triage with a reply limit of 500 tokens (the first setting) | 2 of 12 postings failed; in a repeat on 10 other postings, 4 failed |
| Why | the model thinks before it answers, and the thinking counts under the same limit, so the JSON was cut |
| The same 10 postings with a limit of 2,000 | 0 failed, and fewer tokens in total (35,262 against 52,802: no second attempts) |
| The same 10 postings with thinking switched off, limit 500 | 1 failed, 4 second attempts |
| Triage run with the limit at 2,000 | 21 postings, 21 verdicts, 0 errors, 64,634 tokens, 52 seconds |
| All 31 stored verdicts | 0 strong, 8 possible, 23 no |
| Exploration with a reply limit of 1,000 tokens | 9 steps, 6 searches, 13 probes, 1 board added, then "reply cut off"; 88,589 tokens |
| Exploration with a limit of 4,000 | ended with its report: 5 steps, 2 searches, 15 probes, 0 boards added; 38,441 tokens |
| The board that was added | read by the collector afterwards (3 postings in Switzerland) |

Both limits were raised after this run (2,000 and 4,000). In the second exploration 13 of the
15 probes were board ids the model guessed without a search result, and none of them exists.
That was changed afterwards: see "How the explorer searches" in step 4.

It is built in three steps that can be kept or dropped separately:

| Step | What it adds | Depends on |
|---|---|---|
| 1 | gather, triage, storage, `jobfacts scout` commands | nothing new |
| 2 | the `/scout` page with yes / no | step 1 |
| 3 | runs by itself at the end of `jobfacts daily` | step 1 |
| 4 | the explorer: an agent loop that finds and adds missing employer boards | steps 1 to 3 |

## Words used here

- **Chat model (LLM):** a model that reads text and writes text. The scout sends it one posting
  and gets a short verdict back.
- **Provider:** the company whose API runs the model (Anthropic, DeepSeek, OpenRouter, ...).
- **Token:** the unit providers count and bill; roughly three quarters of an English word.
- **Agent:** a program in which the model's answers decide what happens next. Steps 1 to 3
  are a fixed pipeline: the order is written in code and the model only judges, so every part
  can be tested and the cost is known before the run. Step 4 is an agent.
- **Tool:** a function the model may ask the program to run (search, fetch a page, ...).
  Steps 1 to 3 give the model no tools; step 4 gives it three.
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

Two things about the location filters are easy to get wrong. `remote = true` without `cantons`
means remote postings only. No location filter at all also lets in remote postings that are
meant for other countries. "Anywhere in Switzerland, or remote from Switzerland" is the list
of all 26 cantons together with `remote = true`.

On a developer machine the variable can also stand in the local `.env` file, next to the API
keys: the scout commands read that file first (a variable that is already set wins).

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
  more. A second invalid answer is an error for that posting. A reply with no text at all
  (some providers answer an error that way) counts as an invalid answer too.

### When a posting is judged again

A verdict belongs to (posting, posting text, profile summary + prompt version). A posting is
judged again when its text changes or when the profile summary or the prompt changes. Changing
only the filters does not judge anything again.

### Limits that keep the cost known

- at most `max_postings` postings per run (default 20);
- at most 12,000 characters of each posting are sent, and at most 2,000 tokens are asked
  back. The verdict itself is about 150 tokens; the rest is room for a model that thinks
  before it answers, because its thinking is counted under the same limit (and billed as
  output). A summary longer than 600 characters is cut at a word and ends in "…";
- the run stops when input plus output tokens reach `max_tokens` (default 300,000). When a
  provider does not report its token counts, or reports 0 for text that is not empty, they
  are estimated from the length of the text (1 token per 3 characters, rounded up, which is
  on the high side). A provider that reports wrong counts above zero is believed.

Cost is reported in tokens, not in a currency: prices differ per provider and change.

### Choosing the provider

Every provider is called through the same interface (the OpenAI chat format, which Anthropic,
DeepSeek and OpenRouter all accept), so changing provider means changing an environment
variable, not code.

| Variable | Meaning |
|---|---|
| `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY` | the first one that is set is used, in this order (OpenRouter defaults to `openai/gpt-6-luna`) |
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
`POST /scout/{id}`; the page has no JavaScript. Every item still to decide is always listed;
of the answered and "not a fit" items the newest 200 are.

This is the first page that changes data, so it checks where a request comes from. A browser
sends the saved password along with a form posted from any other site, which would let another
page press the buttons (cross-site request forgery). The server therefore accepts a POST only
when the browser says it comes from this site:

- Browsers add the header `Sec-Fetch-Site` to every request sent over HTTPS (or to
  `localhost`), and a page's scripts cannot set it. `same-origin` is accepted; any other value is refused (`none`, a request typed by the
  user, goes on to the next check).
- Without that header, `Origin` must name this host. A request with neither header (curl, a
  script) is accepted: it is not a browser carrying someone's saved password.

`Origin` alone would not work here. The pages send `Referrer-Policy: no-referrer`, so that job
sites do not learn where a click came from, and under that policy browsers send `Origin: null`
even with a form posted from the same site. That is why `Sec-Fetch-Site` is checked first.
The price: the buttons are refused where the browser sends no `Sec-Fetch-Site`, that is in a
browser too old for it (Safari before 16.4, of 2023) and over plain HTTP to anything but
`localhost`. The deployed pages are HTTPS only. Checked on 6 December 2026 with a headless Chromium-based browser against
the real handler: the post arrives with `Origin: null` and `Sec-Fetch-Site: same-origin` and
is accepted; before the fix the same post was refused.

The yes / no answers are the start of an evaluation: after some weeks, the share of "strong"
verdicts answered yes is the scout's measured precision.

## Step 3: part of the daily run

`jobfacts daily` gets a last step, `scout`. Without `JOBFACTS_SCOUT_PROFILE` it prints that the
scout is off. With it, it runs one scout run. Like the embedding step, it never fails the daily
run: a missing key, an unreadable profile or a provider error prints a warning and is recorded
in the run's warnings. A provider that is down, or a wrong key, fails each posting rather than
the step; the run then records how many failed (`scout: 3 of 20 postings failed (stopped: 3
errors in a row)`), without the provider's own error text.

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

## Step 4: the explorer finds missing employers

This is the first part that is a real agent: the model decides what to do next, and code only
sets the limits and checks the results.

### The goal

Find employers that are missing from the collector, that plausibly hire for roles matching the
profile in or remote from Switzerland, and whose public job board jobfacts can already read.
Add them, so the daily collector reads them from the next run.

### The tools

A **tool** is a function the model may ask the program to run. The model answers with the
tool's name and arguments; the program runs it and sends the result back as the next message.

| Tool | What the code does |
|---|---|
| `web_search(query)` | asks the Brave Search API (up to 20 results) and returns the job boards whose address appears in the results: system, board id, whether the collector has it already, and the titles of the results that led to it; plus up to 8 results that are not a board. Offered only when `BRAVE_API_KEY` is set; without it the model works from what it already knows |
| `probe_board(ats, board_id)` | reads that board with the existing collector code and reports whether it exists, how many postings it has, how many are in Switzerland, a few titles, and whether it is already collected. With web search on, only a board id that code read out of a search result of the same run is probed |
| `add_board(ats, board_id, name, reason)` | adds the board, if every rule below holds |

### The loop

1. The model gets the profile, the list of employers already collected and the limits.
2. It replies with one or more tool calls (for example a search for careers pages on a
   job-board system, then probes of what it found).
3. Code runs each call and sends each result back.
4. Steps 2 and 3 repeat until the model replies with a plain-text report instead of a tool
   call, or a limit is reached: model calls (`max_steps`, default 25), tokens (`max_tokens`,
   default 200,000), minutes (`max_minutes`, default 20), searches (15), probes (40) and
   boards added per run (5). The limits are in the profile's `[explore]` table. One reply may
   be at most 4,000 tokens long, thinking included (fixed in code).

The token budget is checked before each model call and the time limit before each model call
and each tool call, so a run can pass either by one call. In minutes that can be several: a
model call is tried up to three times with a 120-second timeout (about 6 minutes), and a probe
sends up to 25 requests with a 20-second timeout each (about 9 minutes in the worst case). Token counts a provider does
not report are estimated as in step 1. No database transaction stays open while the program
waits for the model.

### How a run ends

| What happens | Recorded as | Next exploration |
|---|---|---|
| the model writes its report | ok | after `every_days` |
| a limit is reached (steps, tokens, minutes) | ok, with a note | after `every_days` |
| the reply is malformed (no message, a tool call without an id) or cut off at the output limit | failed, with a note | at the next daily run |
| the provider or the database fails | failed | at the next daily run |

Boards added before a failure stay. A tool call the program cannot read, but which has an id,
is answered with an error and the loop goes on.

### What code checks before a board is added

The model's word is never enough. `add_board` succeeds only if:

- the board was read successfully by `probe_board` in this same run (the numbers stored are
  the probe's, not the model's);
- it has at least one posting in Switzerland and at most 2,000 postings;
- it is not collected already (board ids are compared without upper and lower case), and the
  owner has not removed it on `/scout` before;
- the run has added fewer than `max_new_boards` boards, and the scout has fewer than 50 active
  boards in total.

Board ids come from a model or from a search result and become part of a web address, so
only letters, digits, `-` and `_` are accepted, and no slashes. Where the id is part of the
path (not of the host name) a dot inside it is accepted too, as in `acme.ai`: never first,
last or doubled, so an id can never be `.` or `..`. Workday is excluded: it is added by hand
after a terms check.

### How the explorer searches

The first version let the model search freely and type board ids itself. In a real run it
probed 40 ids, of which 33 did not exist, and added nothing: free searches return job
aggregators, and the ids were guesses from memory. Three things changed after that run:

- **Search the job-board systems themselves.** The prompt tells the model to start a query
  with `site:` and the host of a job-board system (for example
  `site:jobs.ashbyhq.com Zurich machine learning engineer`). Such a search returns job pages
  on that system, and the address of each page holds the board id.
- **Code reads the id, not the model.** Each result's address is matched against the known
  address forms of the eight systems. With web search on, `probe_board` refuses an id that
  did not come out of a search result of the same run, so the model cannot guess.
- **One search per second.** The Brave plan used here allows one request per second, and
  searches sent back to back were refused. Searches now start at least 1.1 seconds apart, and
  a refused one (HTTP 429) is tried once more.

Measured on 6 December 2026, each a single run with the default limits, Claude Haiku 5.5:

| | Probes | Probed boards that exist | Boards added | Tokens |
|---|---|---|---|---|
| Before | 40 | 7 | 0 | 156,424 |
| After, first run | 15 | 13 | 1 | 126,844 |
| After, with "go on probing when the searches are used up" in the prompt | 23 | 22 | 2 | 196,026 |

In the last run the search answers named 128 boards the collector does not read. Most have no
posting in Switzerland; the two added ones had 10 and 2. Two runs are not a measurement of
how useful the explorer is, only of whether it still guesses.

A probe is bounded, whatever the board answers:

- **No redirects.** A redirect is an answer that says "ask this other address instead". The
  probe never follows one (the board then counts as not read), so its requests go only to the
  fixed hosts of the supported job-board systems.
- **At most 25 requests per board.** The request over the limit is not sent. A board of 2,000
  postings needs at most 20.
- **SmartRecruiters is probed from its list pages only** (titles and locations, 100 postings
  per request), and the probe stops after the first page when the board reports more than
  2,000 postings. A Teamtailor feed gives no total, so a board whose read fills all 20 pages
  counts as too large.

On SmartRecruiters and Ashby, a board is probed and later collected with the country filter,
so only its Swiss postings are read (the daily collector needs one request per SmartRecruiters
posting for the description, and a large employer has thousands worldwide).

The daily collector, which reads an added board from the next run on, follows redirects as it
does for every board in `config/employers.toml`.

An employer deleted from `config/employers.toml` can be added again when its board passes these
checks (a board that stopped answering does not). To keep an added board out for good, remove
it on `/scout`.

### Where added boards live

In the table `scout_boards` (migration `012_scout_boards.sql`), not in `config/employers.toml`.
The collector reads both: the file first, then the scout's boards. A scout board that is also
in the file is skipped, compared without upper and lower case, so the file wins and no board is
read twice. The `/scout` page lists them
with the model's reason, the counts and sample titles, and a **Remove** button. A removed board
is no longer read, its open postings are closed at the next run, and the explorer does not add
it again.

### Cost

Each step sends the whole conversation so far again, so the tokens of a run grow faster than
its number of steps. The token budget is the limit that matters; start with a low `max_steps`
and read the run's line (`explore: ... tokens`) before raising it.

### Commands and schedule

```bash
uv run jobfacts scout explore   # one exploration
uv run jobfacts scout boards    # the boards the scout added or the owner removed
```

In `jobfacts daily` the explorer runs after the triage when the last successful exploration is
older than `every_days` (default 7) less 12 hours. The explorer starts after a collection of
varying length; without the slack, a run that gets there a few minutes earlier than last week's
would wait one more day. Like the rest of the scout step it never fails the daily run, and
`max_minutes` keeps it far from the daily job's time limit.

### What is sent where

The search queries go to Brave; they are written by the model and can contain words from the
profile. Search results and board contents are text from the open web: the prompt tells the
model to treat them as data, and nothing in them can add a board without passing the checks
above. Characters that PostgreSQL text cannot hold (NUL, and half characters called lone
surrogates) are removed or replaced in everything the scout stores, so one in a reply or a
board cannot stop a run.

### What this changes in the project's rules

Until now every employer was added by hand. The explorer adds boards without asking, but only
on job-board systems whose terms were already checked, through the same public APIs. Kinds of
sites that jobfacts cannot read are only named in the explorer's report, for the owner to check.

## Not built

- A check of postings the relevance filter dropped (possible misses for this profile).
- Application drafts, and anything that submits.
- A gap log (what the scout could not find, as input for improving jobfacts).
- A measured accuracy: no verdict has been compared with a label yet. The yes / no answers on
  `/scout` are meant to become that measurement.
