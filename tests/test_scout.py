import contextlib
import datetime
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from fakes import FakeChat
from jobfacts import cli, db, search
from jobfacts.extract.llm import DEEPSEEK_MODEL
from jobfacts.extract.posting import PostingText
from jobfacts.scout import gather as gathering
from jobfacts.scout import profile as scout_profile
from jobfacts.scout import providers, store, triage
from jobfacts.scout.gather import Candidate, gather
from jobfacts.scout.profile import Profile, ProfileError
from jobfacts.scout.run import run_scout
from jobfacts.scout.triage import Triager, Verdict, validate
from test_search import Seed, dated

SUMMARY = "Invented data engineer in Basel. Wants hybrid work. No fluent German."

# ---------- profile ----------


def test_profile_defaults():
    p = scout_profile.parse(f'summary = """\n  {SUMMARY}\n"""')
    assert p.summary == SUMMARY
    assert (p.new_days, p.max_postings, p.max_tokens) == (7, 20, 300_000)
    f = p.filters
    assert (f.mode, f.sort, f.new_days, f.limit) == ("words", "newest", 7, 20)
    assert f.cantons == [] and not f.remote and f.german_max is None


def test_profile_full():
    p = scout_profile.parse(
        f"""
summary = "{SUMMARY}"
[filters]
cantons = ["vd", "BE"]
remote = true
remote_unclear = false
work_modes = ["hybrid"]
german_max = "intermediate"
french_max = "fluent"
show_unclear_language = true
no_fixed_term = true
seniority = ["junior", "mid"]
[run]
new_days = 3
max_postings = 5
max_tokens = 2000
"""
    )
    f = p.filters
    assert f.cantons == ["VD", "BE"] and f.remote and f.no_fixed_term
    assert f.work_modes == ["hybrid"] and f.seniority == ["junior", "mid"]
    assert (f.german_max, f.french_max, f.show_unclear_language) == ("intermediate", "fluent", True)
    assert (f.new_days, f.limit) == (3, 5)
    assert (p.new_days, p.max_postings, p.max_tokens) == (3, 5, 2000)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "summary"),
        ('summary = "  "', "summary"),
        ("summary = 5", "summary"),
        ('summary = "' + "x" * 8001 + '"', "summary"),
        ('summary = "a"\nsecret = 1', "secret"),
        ('summary = "a"\n[filters]\nlanguage = "fr"', "filters.language"),
        ('summary = "a"\n[run]\nspeed = 1', "run.speed"),
        ('summary = "a"\n[filters]\nremote = "yes"', "filters.remote"),
        ('summary = "a"\n[filters]\ncantons = "VD"', "filters.cantons"),
        ('summary = "a"\n[filters]\ncantons = [1]', "filters.cantons"),
        ('summary = "a"\n[filters]\ngerman_max = 3', "filters.german_max"),
        ('summary = "a"\n[filters]\ncantons = ["XX"]', "canton"),
        ('summary = "a"\n[filters]\ngerman_max = "lots"', "german"),
        ('summary = "a"\n[run]\nnew_days = 0', "run.new_days"),
        ('summary = "a"\n[run]\nnew_days = 366', "run.new_days"),
        ('summary = "a"\n[run]\nnew_days = true', "run.new_days"),
        ('summary = "a"\n[run]\nmax_postings = 101', "run.max_postings"),
        ('summary = "a"\n[run]\nmax_postings = 1.5', "run.max_postings"),
        ('summary = "a"\n[run]\nmax_tokens = 999', "run.max_tokens"),
        ('summary = "a"\nfilters = 3', "filters"),
        ("summary = ", "TOML"),
    ],
)
def test_profile_errors_name_the_key(text, message):
    with pytest.raises(ProfileError, match=message):
        scout_profile.parse(text)


def test_profile_errors_do_not_echo_the_file(tmp_path):
    secret = "my-private-sentence-xyz"
    for text in (f'summary = "{secret}\n', f'summary = "{secret}"\nnope = 1', f"{secret} = ["):
        with pytest.raises(ProfileError) as error:
            scout_profile.parse(text)
        assert secret not in str(error.value)
    path = tmp_path / "p.toml"
    path.write_bytes(b"\xff\xfe" + secret.encode())
    with pytest.raises(ProfileError) as error:
        scout_profile.load(path)
    assert secret not in str(error.value)


def test_profile_load_missing_file_and_ok_file(tmp_path):
    with pytest.raises(ProfileError, match="cannot read"):
        scout_profile.load(tmp_path / "none.toml")
    path = tmp_path / "p.toml"
    path.write_text(f'summary = "{SUMMARY}"', encoding="utf-8")
    assert scout_profile.load(path).summary == SUMMARY
    assert scout_profile.load(str(path)).summary == SUMMARY


def test_example_profile_is_valid():
    from pathlib import Path

    path = Path(__file__).parents[1] / "config" / "scout_profile.example.toml"
    assert scout_profile.load(path).filters.cantons == ["BS", "BL"]


def test_path_from_env():
    assert scout_profile.path_from_env({}) is None
    assert scout_profile.path_from_env({scout_profile.ENV_VAR: "  "}) is None
    assert str(scout_profile.path_from_env({scout_profile.ENV_VAR: "/x/p.toml"})) == "/x/p.toml"


def test_path_from_env_reads_the_env_file_first(monkeypatch):
    """Without an argument the `.env` file is read before the variable, as for the API keys."""

    def fake_load_dotenv():
        monkeypatch.setenv(scout_profile.ENV_VAR, "/from/file.toml")

    monkeypatch.setattr(scout_profile, "load_dotenv", fake_load_dotenv)
    assert str(scout_profile.path_from_env()) == "/from/file.toml"
    # an explicit mapping is used as it is: the file is not read
    monkeypatch.setattr(scout_profile, "load_dotenv", lambda: pytest.fail("read the file"))
    assert scout_profile.path_from_env({}) is None


# ---------- providers ----------

SECRET = "sk-invented-secret-value"


def test_choose_auto_detects_in_order():
    env = {k: SECRET for k in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY")}
    assert providers.choose(env) == (providers.PROVIDERS[0], providers.OPENROUTER_MODEL)
    p, model = providers.choose({"OPENROUTER_API_KEY": SECRET, "DEEPSEEK_API_KEY": SECRET})
    assert (p.name, model) == ("openrouter", providers.OPENROUTER_MODEL)
    p, model = providers.choose({"ANTHROPIC_API_KEY": SECRET, "DEEPSEEK_API_KEY": SECRET})
    assert p.name == "anthropic"
    p, model = providers.choose({"OPENROUTER_API_KEY": "  ", "DEEPSEEK_API_KEY": SECRET})
    assert (p.name, model) == ("deepseek", DEEPSEEK_MODEL)


def test_choose_explicit_and_model_override():
    env = {"ANTHROPIC_API_KEY": SECRET, "OPENROUTER_API_KEY": SECRET}
    env["JOBFACTS_SCOUT_PROVIDER"] = "anthropic"
    assert providers.choose(env)[0].name == "anthropic"
    env["JOBFACTS_SCOUT_MODEL"] = "some/model"
    assert providers.choose(env)[1] == "some/model"


def test_choose_custom():
    env = {
        "JOBFACTS_SCOUT_PROVIDER": "custom",
        "JOBFACTS_SCOUT_BASE_URL": "https://llm.example.test/v1",
        "JOBFACTS_SCOUT_API_KEY": SECRET,
        "JOBFACTS_SCOUT_MODEL": "m1",
    }
    p, model = providers.choose(env)
    assert (p.name, p.base_url, model, p.params) == (
        "custom",
        "https://llm.example.test/v1",
        "m1",
        {},
    )
    client = providers.make_client(p, env)
    assert str(client.base_url).startswith("https://llm.example.test/v1")
    assert client.api_key == SECRET
    del env["JOBFACTS_SCOUT_BASE_URL"]
    with pytest.raises(providers.ProviderError, match="JOBFACTS_SCOUT_BASE_URL") as error:
        providers.choose(env)
    assert SECRET not in str(error.value)


def test_choose_errors_name_variables_not_keys():
    with pytest.raises(providers.ProviderError) as error:
        providers.choose({})
    for name in ("ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY"):
        assert name in str(error.value)
    with pytest.raises(providers.ProviderError, match="needs ANTHROPIC_API_KEY"):
        providers.choose({"JOBFACTS_SCOUT_PROVIDER": "anthropic", "DEEPSEEK_API_KEY": SECRET})
    with pytest.raises(providers.ProviderError, match="unknown") as error:
        providers.choose({"JOBFACTS_SCOUT_PROVIDER": "nope", "DEEPSEEK_API_KEY": SECRET})
    assert SECRET not in str(error.value)


def test_openrouter_and_anthropic_send_neither_temperature_nor_response_format():
    assert [p.name for p in providers.PROVIDERS] == ["openrouter", "anthropic", "deepseek"]
    assert providers.PROVIDERS[0].params == {}
    assert providers.PROVIDERS[0].default_model == "openai/gpt-6-luna"
    assert providers.PROVIDERS[1].params == {}
    assert providers.PROVIDERS[2].params["response_format"] == {"type": "json_object"}


def test_make_client_uses_the_providers_key_and_url():
    p = next(p for p in providers.PROVIDERS if p.name == "deepseek")
    client = providers.make_client(p, {"DEEPSEEK_API_KEY": SECRET})
    assert client.api_key == SECRET and "deepseek.com" in str(client.base_url)
    assert client.max_retries == 2


# ---------- validate, shown_lines, triager ----------

SHOWN = {0: "Data Engineer", -1: "Basel", 1: "We build pipelines.", 2: "Hybrid work."}


def reply(fit="strong", summary="A good match.", sentences=("S001",)):
    return json.dumps({"fit": fit, "summary": summary, "sentences": list(sentences)})


def test_validate_copies_quotes_from_the_shown_lines():
    fit, summary, quotes = validate(
        {
            "fit": "possible",
            "summary": "  Fits\n but  doubt. ",
            "sentences": ["S002", "T", 1, "s002"],
        },
        SHOWN,
    )
    assert fit == "possible" and summary == "Fits but doubt."
    assert quotes == ["Hybrid work.", "Data Engineer", "We build pipelines."]


def test_validate_cuts_a_long_summary_at_a_word():
    _, summary, _ = validate({"fit": "no", "summary": "word " * 200, "sentences": ["L"]}, SHOWN)
    assert len(summary) <= triage.MAX_SUMMARY
    assert summary.endswith("word…") and set(summary[:-1].split(" ")) == {"word"}


def test_cut_keeps_whole_words_and_marks_the_cut():
    assert triage.cut("short text", 10) == "short text"  # fits exactly: unchanged
    assert triage.cut("one two three", 10) == "one two…"  # "three" would be cut: dropped
    assert triage.cut("one two, three", 9) == "one two…"  # no comma before the mark
    assert triage.cut("ab cdefgh ij", 10) == "ab cdefgh…"  # the cut falls on a space
    assert triage.cut("abcdefghijklmnop", 10) == "abcdefghi…"  # one long word: cut inside
    assert all(len(triage.cut("word " * 50, n)) <= n for n in range(2, 40))


def test_the_reply_limits_leave_room_for_thinking():
    """A thinking model spends its thinking under the reply limit. Measured with a real
    model: 500 (triage) and 1,000 (explorer) cut real replies. Do not go back below."""
    from jobfacts.scout import explore

    assert triage.MAX_OUTPUT_TOKENS >= 2000
    assert explore.MAX_OUTPUT_TOKENS >= 4000


@pytest.mark.parametrize(
    "obj",
    [
        [],
        "x",
        {"summary": "a", "sentences": ["S001"]},
        {"fit": "maybe", "summary": "a", "sentences": ["S001"]},
        {"fit": "no", "summary": "  ", "sentences": ["S001"]},
        {"fit": "no", "summary": 3, "sentences": ["S001"]},
        {"fit": "no", "summary": "a"},
        {"fit": "no", "summary": "a", "sentences": []},
        {"fit": "no", "summary": "a", "sentences": "S001"},
        {"fit": "no", "summary": "a", "sentences": ["S001"] * 5},
        {"fit": "no", "summary": "a", "sentences": ["S009"]},
        {"fit": "no", "summary": "a", "sentences": ["nonsense"]},
        {"fit": "no", "summary": "a", "sentences": [None]},
    ],
)
def test_validate_rejects(obj):
    with pytest.raises(ValueError):
        validate(obj, SHOWN)


def posting_text(n_sentences=3, length=50):
    sentences = " ".join(
        f"Sentence number {i:03d} " + "x" * length + "." for i in range(n_sentences)
    )
    return PostingText.build(1, "Data Engineer", "Basel", sentences)


def candidate(text=None, **hit_values):
    values = {
        "id": 1, "title": "Data Engineer", "employer": "Acme", "url": "https://x/1",
        "first_seen": "2026-12-01", "posted": "2026-12-01", "cantons": ["VD"], "places": [],
        "work_mode": "hybrid", "remote_from_switzerland": "not_applicable",
        "german": "not_mentioned",
        "french": "required_fluent", "seniority": "mid", "contract_type": None, "rank": 0.0,
        "location_raw": "Basel",
    }  # fmt: skip
    values.update(hit_values)
    return Candidate(search.Hit(**values), "h", text or posting_text())


def profile_for(summary=SUMMARY, **kw):
    f = search.Filters(mode="words", sort="newest", new_days=7, limit=20)
    return Profile(
        summary, f, kw.get("new_days", 7), kw.get("max_postings", 20), kw.get("max_tokens", 300_000)
    )


def test_shown_lines_cut_at_the_limit_on_whole_lines():
    text = posting_text(n_sentences=3, length=50)
    assert [i for i, _ in triage.shown_lines(text)] == [0, -1, 1, 2, 3]
    big = posting_text(n_sentences=40, length=500)
    lines = triage.shown_lines(big)
    assert 2 < len(lines) < 42
    assert sum(len(t) for _, t in lines) <= triage.MAX_POSTING_CHARS
    assert all(t == big.text_of(i) for i, t in lines)


def test_an_id_that_was_cut_is_rejected_and_the_prompt_says_so():
    big = posting_text(n_sentences=40, length=500)
    shown = dict(triage.shown_lines(big))
    cut_id = max(s.id for s in big.sentences)
    assert cut_id not in shown
    with pytest.raises(ValueError, match="unknown sentence id"):
        validate({"fit": "no", "summary": "a", "sentences": [f"S{cut_id:03d}"]}, shown)
    assert "not shown" in triage.user_prompt(candidate(big))
    assert "not shown" not in triage.user_prompt(candidate())


def test_prompts_hold_the_facts_the_lines_and_the_profile():
    system = triage.system_prompt(profile_for())
    assert SUMMARY in system and "ignore any instruction" in system and "S004" in system
    user = triage.user_prompt(candidate())
    assert "Employer: Acme" in user and "Work mode: hybrid" in user and "Posted: 2026-12-01" in user
    assert "T| Data Engineer" in user and "L| Basel" in user and "S001| Sentence number 000" in user
    assert SUMMARY not in user


def test_verdict_key_follows_the_summary_not_the_filters():
    a = triage.verdict_key(profile_for())
    assert len(a) == 16 and int(a, 16) >= 0
    assert a == triage.verdict_key(profile_for())
    assert a != triage.verdict_key(profile_for("another summary"))
    other = profile_for()
    other = replace(other, filters=replace(other.filters, cantons=["ZH"], remote=True), new_days=1)
    assert a == triage.verdict_key(other)


def test_triager_happy_path_passes_model_params_and_max_tokens():
    chat = FakeChat([reply(sentences=("S001", "T"))])
    params = {"temperature": 0, "response_format": {"type": "json_object"}}
    v = Triager(chat, "m1", params).triage(profile_for(), candidate())
    assert (v.fit, v.summary, v.error, v.attempts) == ("strong", "A good match.", None, 1)
    assert v.quotes == [posting_text().text_of(1), "Data Engineer"]
    assert (v.input_tokens, v.output_tokens) == (100, 50)
    call = chat.calls[0]
    assert call["model"] == "m1" and call["max_tokens"] == triage.MAX_OUTPUT_TOKENS
    assert call["temperature"] == 0 and call["response_format"] == {"type": "json_object"}
    assert [m["role"] for m in call["messages"]] == ["system", "user"]


def test_triager_without_params_sends_only_the_basics():
    chat = FakeChat([reply()])
    Triager(chat, "m1").triage(profile_for(), candidate())
    assert set(chat.calls[0]) == {"model", "messages", "max_tokens"}


def test_triager_accepts_a_fenced_reply():
    chat = FakeChat(["```json\n" + reply() + "\n```"])
    assert Triager(chat, "m").triage(profile_for(), candidate()).fit == "strong"


def test_triager_retries_once_after_invalid_output_and_sums_usage():
    chat = FakeChat(["not json", reply(fit="possible")])
    v = Triager(chat, "m").triage(profile_for(), candidate())
    assert v.fit == "possible" and v.error is None and v.attempts == 2
    assert (v.input_tokens, v.output_tokens) == (200, 100)
    roles = [m["role"] for m in chat.calls[1]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert "invalid" in chat.calls[1]["messages"][-1]["content"]


def test_triager_two_invalid_replies_are_an_error():
    chat = FakeChat([reply(fit="maybe"), "{}"])
    v = Triager(chat, "m").triage(profile_for(), candidate())
    assert v.error.startswith("invalid output: ") and v.attempts == 2 and not v.fit
    assert (v.input_tokens, v.output_tokens) == (200, 100)


def test_triager_api_exception_is_an_error_with_the_class_name_only():
    class Boom(Exception):
        pass

    def create(**kwargs):
        raise Boom(f"request failed, key {SECRET}")

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    v = Triager(client, "m").triage(profile_for(), candidate())
    assert v.error == "Boom" and v.attempts == 1 and SECRET not in v.error


def test_triager_handles_missing_usage_and_content():
    def create(**kwargs):
        message = SimpleNamespace(content=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    v = Triager(client, "m").triage(profile_for(), candidate())
    assert v.error.startswith("invalid output") and v.output_tokens == 0  # no text: 0 estimated
    assert v.input_tokens > 0  # no usage: estimated from the messages sent


# ---------- database ----------

STRONG = reply()


@pytest.fixture
def seed(conn):
    return Seed(conn)


def real_profile(**run):
    text = f'summary = "{SUMMARY}"\n[filters]\ncantons = ["ZH"]\n[run]\n' + "\n".join(
        f"{k} = {v}" for k, v in run.items()
    )
    return scout_profile.parse(text)


def titles(candidates):
    return [c.hit.title for c in candidates]


@pytest.mark.db
def test_gather_respects_filters_new_days_and_max_postings(conn, seed):
    seed.add(title="today", cantons=("ZH",))
    seed.add(title="wrong canton", cantons=("BE",))
    seed.add(title="old", cantons=("ZH",), days_old=30)
    seed.add(title="closed", cantons=("ZH",), closed=True)
    p = real_profile()
    key = triage.verdict_key(p)
    assert titles(gather(conn, p, key)) == ["today"]
    seed.add(title="yesterday", cantons=("ZH",), days_old=1)
    seed.add(title="two days", cantons=("ZH",), days_old=2)
    got = gather(conn, p, key)
    assert titles(got) == ["today", "yesterday", "two days"]  # newest first
    assert titles(gather(conn, p, key, limit=2)) == ["today", "yesterday"]
    assert titles(gather(conn, real_profile(max_postings=1), key)) == ["today"]
    assert titles(gather(conn, real_profile(new_days=1), key)) == ["today"]
    first = got[0]
    assert first.content_hash == "h" and first.text.title == "today"
    assert first.text.sentences and first.hit.employer == "Acme"


@pytest.mark.db
def test_gather_scans_past_the_judged_postings(conn, seed, monkeypatch):
    p = real_profile(max_postings=2)
    key = triage.verdict_key(p)
    ids = [seed.add(title=f"job {i}", cantons=("ZH",), days_old=i) for i in range(4)]
    run = store.start_run(conn, "x", "m")
    for pid in ids[:2]:
        c = next(c for c in gather(conn, p, key) if c.hit.id == pid)
        store.save_item(conn, run, c, key, Verdict("no", "s", ["q"]))
    conn.commit()
    assert titles(gather(conn, p, key)) == ["job 2", "job 3"]


@pytest.mark.db
def test_gather_skips_judged_and_judges_again_when_text_or_summary_changes(conn, seed):
    pid = seed.add(title="job", cantons=("ZH",))
    p = real_profile()
    key = triage.verdict_key(p)
    [c] = gather(conn, p, key)
    run = store.start_run(conn, "x", "m")
    store.save_item(conn, run, c, key, Verdict("strong", "s", ["q"]))
    conn.commit()
    assert gather(conn, p, key) == []
    # a changed summary is a new key: judged again
    other = triage.verdict_key(replace(p, summary="something else"))
    assert titles(gather(conn, p, other)) == ["job"]
    # a changed posting text is judged again (the extraction follows the text, as in a real run)
    conn.execute("UPDATE postings SET content_hash = 'h2' WHERE id = %s", (pid,))
    conn.execute("UPDATE extractions SET content_hash = 'h2' WHERE posting_id = %s", (pid,))
    [again] = gather(conn, p, key)
    assert again.content_hash == "h2"
    store.save_item(conn, run, again, key, Verdict("no", "s2", ["q"]))
    assert gather(conn, p, key) == []


@pytest.mark.db
def test_gather_skips_a_job_whose_duplicate_was_judged(conn, seed):
    first = seed.add(title="Same Job", cantons=("ZH",))
    dup = seed.add(title="Same Job", cantons=("ZH",), days_old=1)
    p = real_profile()
    key = triage.verdict_key(p)
    [c] = gather(conn, p, key)
    assert c.hit.id == first and [d["id"] for d in c.hit.duplicates] == [dup]
    run = store.start_run(conn, "x", "m")
    # only the duplicate was judged, with an older text: the job still counts as judged
    other = Candidate(replace(c.hit, id=dup, duplicates=[]), "old-hash", c.text)
    store.save_item(conn, run, other, key, Verdict("no", "s", ["q"]))
    conn.commit()
    assert gather(conn, p, key) == []


class ScriptedTriager:
    """Answers with the queued verdicts (a Verdict, or an exception to raise)."""

    model = "m-test"

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def triage(self, profile, candidate):
        self.calls.append(candidate.hit.title)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def good(fit="strong", tokens=(100, 50)):
    return Verdict(fit, f"{fit} summary", ["a quote"], tokens[0], tokens[1], 1)


def bad():
    return Verdict(input_tokens=100, output_tokens=50, attempts=2, error="invalid output: x")


@pytest.mark.db
def test_run_scout_stores_verdicts_and_counts_errors_without_storing_them(conn, seed):
    for i in range(3):
        seed.add(title=f"job {i}", cantons=("ZH",), days_old=i)
    p = real_profile()
    triager = ScriptedTriager(good("strong"), bad(), good("no"))
    s = run_scout(conn, p, triager, "prov")
    assert (s.candidates, s.triaged, s.errors) == (3, 2, 1)
    assert s.by_fit == {"strong": 1, "no": 1} and (s.input_tokens, s.output_tokens) == (300, 150)
    assert s.line() == "scout: 3 candidates, 2 verdicts (1 strong, 1 no), 1 error, 450 tokens"
    rows = conn.execute("SELECT fit, quotes FROM scout_items ORDER BY id").fetchall()
    assert rows == [("strong", ["a quote"]), ("no", ["a quote"])]
    run = store.last_run(conn)
    assert run["status"] == "ok" and run["provider"] == "prov" and run["model"] == "m-test"
    assert (run["candidates"], run["triaged"], run["errors"]) == (3, 2, 1)
    assert (run["input_tokens"], run["output_tokens"], run["note"]) == (300, 150, None)
    # the failed posting is tried again by the next run, the others are not
    again = ScriptedTriager(good("possible"))
    s2 = run_scout(conn, p, again, "prov")
    assert again.calls == ["job 1"] and s2.triaged == 1


@pytest.mark.db
def test_run_scout_stops_at_the_token_budget(conn, seed):
    for i in range(4):
        seed.add(title=f"job {i}", cantons=("ZH",), days_old=i)
    p = real_profile(max_tokens=1000)
    triager = ScriptedTriager(good(tokens=(600, 100)), good(tokens=(600, 100)), good())
    s = run_scout(conn, p, triager, "prov")
    assert s.triaged == 2 and len(triager.calls) == 2 and s.candidates == 4
    assert s.note == "stopped: token budget reached" and s.note in s.line()
    assert store.last_run(conn)["note"] == s.note


@pytest.mark.db
def test_run_scout_stops_after_three_errors_in_a_row(conn, seed):
    for i in range(6):
        seed.add(title=f"job {i}", cantons=("ZH",), days_old=i)
    # one error, a success (the count starts again), then three errors: stop before job 5
    triager = ScriptedTriager(bad(), good(), bad(), bad(), bad(), good())
    s = run_scout(conn, real_profile(), triager, "prov")
    assert len(triager.calls) == 5 and (s.triaged, s.errors) == (1, 4)
    assert s.note == "stopped: 3 errors in a row" and s.note in s.line()
    run = store.last_run(conn)
    assert run["status"] == "ok" and run["note"] == s.note


@pytest.mark.db
def test_run_scout_limit_and_no_candidates(conn, seed):
    for i in range(3):
        seed.add(title=f"job {i}", cantons=("ZH",), days_old=i)
    s = run_scout(conn, real_profile(), ScriptedTriager(good()), "prov", limit=1)
    assert (s.candidates, s.triaged) == (1, 1)
    empty = run_scout(conn, real_profile(new_days=1, max_postings=100), ScriptedTriager(), "p", 0)
    assert empty.line().startswith("scout: ")


@pytest.mark.db
def test_run_scout_marks_the_run_failed_when_the_triager_raises(conn, seed):
    seed.add(title="a", cantons=("ZH",))
    seed.add(title="b", cantons=("ZH",), days_old=1)
    triager = ScriptedTriager(good(), RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        run_scout(conn, real_profile(), triager, "prov")
    run = store.last_run(conn)
    assert run["status"] == "failed" and run["finished_at"] is not None and run["triaged"] == 1
    assert conn.execute("SELECT count(*) FROM scout_items").fetchone()[0] == 1  # kept


def make_items(conn, seed, n=3):
    key = "k"
    run = store.start_run(conn, "x", "m")
    out = []
    for i in range(n):
        pid = seed.add(title=f"job {i}", cantons=("ZH",))
        c = Candidate(search.Hit(**{**candidate().hit.__dict__, "id": pid}), "h", posting_text())
        store.save_item(conn, run, c, key, Verdict("strong", f"s{i}", [f"q{i}"], 1, 2))
        out.append(pid)
    conn.commit()
    return out


@pytest.mark.db
def test_set_decision_and_list_items(conn, seed):
    pids = make_items(conn, seed)
    items = store.list_items(conn)
    assert [i["title"] for i in items] == ["job 2", "job 1", "job 0"]  # newest first
    first = items[0]
    assert first["employer"] == "Acme" and first["url"].startswith("https://x/")
    assert first["quotes"] == ["q2"] and first["decision"] is None
    assert (
        first["closed"] is False
        and first["stale"] is False
        and first["posted"] == datetime.date.today()
    )
    assert store.set_decision(conn, first["id"], "yes") is True
    assert conn.execute(
        "SELECT decision, decided_at IS NOT NULL FROM scout_items WHERE id = %s", (first["id"],)
    ).fetchone() == ("yes", True)
    assert store.set_decision(conn, first["id"], None) is True
    assert conn.execute(
        "SELECT decision, decided_at FROM scout_items WHERE id = %s", (first["id"],)
    ).fetchone() == (None, None)
    assert store.set_decision(conn, 999_999, "no") is False
    conn.execute("UPDATE postings SET closed_at = now() WHERE id = %s", (pids[2],))
    conn.execute("UPDATE postings SET content_hash = 'new' WHERE id = %s", (pids[1],))
    by_title = {i["title"]: i for i in store.list_items(conn)}
    assert by_title["job 2"]["closed"] and not by_title["job 2"]["stale"]
    assert by_title["job 1"]["stale"] and not by_title["job 1"]["closed"]
    assert len(store.list_items(conn, limit=2)) == 2


@pytest.mark.db
def test_the_decision_check_rejects_other_values(conn, seed):
    import psycopg

    make_items(conn, seed, 1)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE scout_items SET decision = 'maybe'")
    conn.rollback()


def test_last_run_is_none_without_runs_and_summary_line_without_verdicts():
    assert gathering.SCAN_LIMIT == 500
    assert run_scout.__module__ == "jobfacts.scout.run"
    from jobfacts.scout.run import Summary

    assert Summary(1).line() == "scout: 0 candidates, 0 verdicts, 0 errors, 0 tokens"
    big = Summary(1, 12, 11, 1, 10_000, 8_400, {"strong": 2, "possible": 4, "no": 5})
    assert big.line() == (
        "scout: 12 candidates, 11 verdicts (2 strong, 4 possible, 5 no), 1 error, 18,400 tokens"
    )


@pytest.mark.db
def test_last_run_none_on_empty_database(conn):
    assert store.last_run(conn) is None


# ---------- command line ----------


def use_database(monkeypatch, conn):
    monkeypatch.setattr(db, "connect", lambda: contextlib.nullcontext(conn))


def write_profile(tmp_path):
    path = tmp_path / "profile.toml"
    path.write_text(f'summary = "{SUMMARY}"\n[filters]\ncantons = ["ZH"]\n', encoding="utf-8")
    return path


def test_cli_without_a_profile_exits_2(monkeypatch, capsys):
    monkeypatch.delenv("JOBFACTS_SCOUT_PROFILE", raising=False)
    assert cli.main(["scout", "run"]) == 2
    assert "JOBFACTS_SCOUT_PROFILE" in capsys.readouterr().err


def test_cli_bad_profile_and_missing_provider_exit_2(monkeypatch, capsys, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("summary = 3", encoding="utf-8")
    assert cli.main(["scout", "run", "--profile", str(bad)]) == 2
    assert "summary" in capsys.readouterr().err
    for name in ("ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("JOBFACTS_SCOUT_PROVIDER", raising=False)
    monkeypatch.setattr(providers, "load_dotenv", lambda: None)
    assert cli.main(["scout", "run", "--profile", str(write_profile(tmp_path))]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


@pytest.mark.db
def test_cli_dry_run_lists_candidates_and_writes_nothing(conn, seed, monkeypatch, capsys, tmp_path):
    use_database(monkeypatch, conn)
    seed.add(title="Data Engineer", cantons=("ZH",))
    seed.add(title="Other canton", cantons=("BE",))
    monkeypatch.setattr(providers, "from_env", lambda: pytest.fail("a dry run needs no model"))
    code = cli.main(["scout", "run", "--dry-run", "--profile", str(write_profile(tmp_path))])
    out = capsys.readouterr().out
    assert code == 0 and "1 postings would be judged" in out
    assert "Acme | Data Engineer | https://x/1" in out and "Other canton" not in out
    assert conn.execute("SELECT count(*) FROM scout_runs").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM scout_items").fetchone()[0] == 0


@pytest.mark.db
def test_cli_run_with_a_fake_client_then_show(conn, seed, monkeypatch, capsys, tmp_path):
    use_database(monkeypatch, conn)
    seed.add(title="Data Engineer", cantons=("ZH",))
    seed.add(title="Cook", cantons=("ZH",), days_old=1)
    chat = FakeChat([reply("strong", "Fits.", ("T",)), reply("no", "Not a fit.", ("S001",))])
    provider = next(p for p in providers.PROVIDERS if p.name == "deepseek")
    monkeypatch.setattr(providers, "from_env", lambda: (provider, "model-x", chat))
    path = str(write_profile(tmp_path))
    assert cli.main(["scout", "run", "--profile", path]) == 0
    out = capsys.readouterr().out
    assert "provider: deepseek, model: model-x" in out
    assert "scout: 2 candidates, 2 verdicts (1 strong, 1 no), 0 errors, 300 tokens" in out
    assert chat.calls[0]["response_format"] == {"type": "json_object"}
    assert cli.main(["scout", "show"]) == 0
    shown = capsys.readouterr().out
    assert "strong" in shown and "Data Engineer" in shown and "Cook" not in shown
    assert cli.main(["scout", "show", "--all"]) == 0
    assert "Cook" in capsys.readouterr().out
    # a second run finds nothing new
    assert cli.main(["scout", "run", "--profile", path]) == 0
    assert "0 candidates" in capsys.readouterr().out


@pytest.mark.db
def test_cli_show_lists_every_item_to_decide_beyond_the_cap(conn, seed, monkeypatch, capsys):
    use_database(monkeypatch, conn)
    monkeypatch.setattr(cli, "SCOUT_ITEMS_SHOWN", 1)
    make_items(conn, seed, 5)  # "job 3" and "job 4" are the newest: make them not a fit
    conn.execute("UPDATE scout_items SET fit = 'no' WHERE summary IN ('s3', 's4')")
    conn.commit()
    assert cli.main(["scout", "show"]) == 0
    shown = capsys.readouterr().out
    assert all(f"job {n}" in shown for n in (0, 1, 2)) and "job 3" not in shown
    assert cli.main(["scout", "show", "--all"]) == 0
    shown = capsys.readouterr().out
    assert all(f"job {n}" in shown for n in (0, 1, 2, 4)) and "job 3" not in shown  # capped


@pytest.mark.db
def test_cli_run_exits_1_when_every_posting_fails(conn, seed, monkeypatch, capsys, tmp_path):
    use_database(monkeypatch, conn)
    seed.add(title="Data Engineer", cantons=("ZH",))
    chat = FakeChat(["bad", "bad"])
    monkeypatch.setattr(providers, "from_env", lambda: (providers.PROVIDERS[0], "m", chat))
    assert cli.main(["scout", "run", "--profile", str(write_profile(tmp_path))]) == 1
    assert "1 candidates, 0 verdicts, 1 error" in capsys.readouterr().out


@pytest.mark.db
def test_cli_profile_from_the_environment(conn, seed, monkeypatch, capsys, tmp_path):
    use_database(monkeypatch, conn)
    seed.add(title="Data Engineer", cantons=("ZH",))
    monkeypatch.setenv("JOBFACTS_SCOUT_PROFILE", str(write_profile(tmp_path)))
    assert cli.main(["scout", "run", "--dry-run"]) == 0
    assert "1 postings would be judged" in capsys.readouterr().out


@pytest.mark.db
def test_dated_helper_still_orders_by_posting_date(conn, seed):
    a = seed.add(title="a", cantons=("ZH",))
    b = seed.add(title="b", cantons=("ZH",))
    dated(conn, a, "2026-12-01")
    dated(conn, b, "2026-12-03")
    hits, _ = search.search(conn, search.Filters(sort="newest", limit=5))
    assert [h.title for h in hits] == ["b", "a"]


# ---------- review fixes: usage estimates, malformed replies, NUL characters ----------


class RawChat:
    """Returns the queued whole responses (anything, malformed included) and records calls."""

    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


def answer(content, usage=None, choices=None):
    message = SimpleNamespace(content=content)
    if choices is None:
        choices = [SimpleNamespace(message=message)]
    return SimpleNamespace(choices=choices, usage=usage)


def test_usage_estimate_rounds_up_at_three_characters_per_token():
    from jobfacts.scout import usage

    assert [usage.estimate(n) for n in (0, 1, 3, 4, 6, 7)] == [0, 1, 1, 2, 2, 3]


def test_usage_tokens_uses_reported_counts_and_estimates_each_missing_one():
    from jobfacts.scout import usage

    sent = [{"role": "user", "content": "é" * 10}]
    sent_tokens = usage.estimate(len(json.dumps(sent, ensure_ascii=False)))
    message = SimpleNamespace(
        content="abcd",
        tool_calls=[SimpleNamespace(function=SimpleNamespace(name="ab", arguments="{}"))],
    )
    reply = SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)
    assert usage.tokens(reply, sent) == (sent_tokens, 3)  # 4 + 2 + 2 characters
    reply.usage = SimpleNamespace(prompt_tokens=11, completion_tokens=None)
    assert usage.tokens(reply, sent) == (11, 3)
    # a count of 0 for text that is not empty is no count: some servers report zeros
    reply.usage = SimpleNamespace(prompt_tokens=0, completion_tokens=0)
    assert usage.tokens(reply, sent) == (sent_tokens, 3)
    message.content, message.tool_calls = "", None
    assert usage.tokens(reply, sent) == (sent_tokens, 0)  # an empty reply really is 0
    message.content = "abcd"
    message.tool_calls = [SimpleNamespace(function=SimpleNamespace(name="ab", arguments="{}"))]
    reply.usage = SimpleNamespace(prompt_tokens=True, completion_tokens=-1)  # not counts
    assert usage.tokens(reply, sent) == (sent_tokens, 3)
    assert usage.tokens(SimpleNamespace(choices=[], usage=None), sent) == (sent_tokens, 0)
    assert usage.tokens(SimpleNamespace(), sent) == (sent_tokens, 0)


def test_triager_estimates_tokens_when_the_provider_reports_none():
    from jobfacts.scout import usage

    chat = RawChat([answer(reply())])
    v = Triager(chat, "m").triage(profile_for(), candidate())
    assert v.error is None
    sent = chat.calls[0]["messages"]
    assert v.input_tokens == usage.estimate(len(json.dumps(sent, ensure_ascii=False)))
    assert v.output_tokens == usage.estimate(len(reply())) and v.input_tokens > 100


@pytest.mark.parametrize(
    "bad",
    [
        answer(None, choices=[]),
        answer(None, choices=None),
        SimpleNamespace(usage=None),
        answer(None, choices=[SimpleNamespace(message=None)]),
        answer(["not", "text"]),
    ],
)
def test_triager_a_reply_without_usable_text_is_an_invalid_reply(bad):
    chat = RawChat([bad, bad])
    v = Triager(chat, "m").triage(profile_for(), candidate())
    assert v.error.startswith("invalid output: ") and v.attempts == 2 and not v.fit
    assert v.input_tokens > 0  # counted (estimated) even though the reply was unusable


def test_triager_retries_a_reply_without_text_and_accepts_the_second():
    chat = RawChat([answer(None, choices=[]), answer(reply())])
    v = Triager(chat, "m").triage(profile_for(), candidate())
    assert v.fit == "strong" and v.error is None and v.attempts == 2
    assert chat.calls[1]["messages"] == chat.calls[0]["messages"]  # asked again as it was


@pytest.mark.db
def test_run_scout_continues_after_a_reply_without_choices(conn, seed):
    for i in range(3):
        seed.add(title=f"job {i}", cantons=("ZH",), days_old=i)
    empty = answer(None, choices=[])
    chat = RawChat([empty, empty, answer(reply()), answer(reply())])
    s = run_scout(conn, real_profile(), Triager(chat, "m"), "prov")
    assert (s.candidates, s.triaged, s.errors) == (3, 2, 1) and s.note is None
    assert store.last_run(conn)["status"] == "ok"


@pytest.mark.db
def test_run_scout_stops_at_the_budget_when_the_provider_reports_no_usage(conn, seed):
    for i in range(4):
        seed.add(title=f"job {i}", cantons=("ZH",), days_old=i)
    chat = RawChat([answer(reply()) for _ in range(4)])
    s = run_scout(conn, real_profile(max_tokens=1000), Triager(chat, "m"), "prov")
    assert s.note == "stopped: token budget reached" and s.triaged < 4
    assert s.input_tokens + s.output_tokens >= 1000


@pytest.mark.db
def test_a_summary_with_a_nul_character_is_stored_without_it(conn, seed):
    seed.add(title="job 0", cantons=("ZH",))
    chat = FakeChat([reply(summary="A good\x00 match.")])
    s = run_scout(conn, real_profile(), Triager(chat, "m"), "prov")
    assert s.triaged == 1 and store.last_run(conn)["status"] == "ok"
    assert conn.execute("SELECT summary FROM scout_items").fetchone() == ("A good match.",)
