"""Private places (src/jobfacts/private.py): postings kept out of every page and default search.

Every employer, place and title here is invented."""

import contextlib
import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jobfacts import daily, private, search
from jobfacts.collect import store as collect_store
from jobfacts.collect.boards import smartrecruiters, workday
from jobfacts.collect.posting import BoardRead, Posting
from jobfacts.collect.run import collect
from jobfacts.extract import run as extract_run
from jobfacts.grouping import group_rows
from jobfacts.scout import gather, store
from jobfacts.scout import profile as scout_profile
from jobfacts.scout.triage import Verdict
from jobfacts.web import app as webapp
from jobfacts.web import params
from test_scout import posting_text
from test_search import Seed, cli_search
from test_web import PASSWORD, basic, make_client

PRIVATE_TITLE = "Quokka Wrangler"
PRIVATE_EMPLOYER = "Hidden Works Ltd"
PUBLIC_TITLE = "Public Wrangler"

CONFIG = """
places = ["Exampleville", "Testburg Nord"]

[[employer]]
name = "Hidden Works Ltd"
ats = "fake"
board_id = "hidden"
"""


def write(tmp_path, text, name="private.toml") -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


def public_file(tmp_path, *lines) -> Path:
    body = "".join(f'[[employer]]\nname="{n}"\nats="fake"\nboard_id="{b}"\n' for n, b in lines)
    return write(tmp_path, body or "employer = []\n", "employers.toml")


def post(job_id, location, title="Role"):
    return Posting(job_id, f"https://example.test/{job_id}", title, location, "Text")


def flags(conn):
    return dict(conn.execute("SELECT source_job_id, private FROM postings"))


def states(conn):
    return dict(conn.execute("SELECT source_job_id, closed_at IS NOT NULL FROM postings"))


# ---------- the file and the matching (no database) ----------


def test_places_match_whole_words_without_case_or_accents():
    config = private.parse('places = ["Éxampleville", "Testburg Nord"]\n')
    assert config.matches("EXAMPLEVILLE, XX")
    assert config.matches("Berlin / examplevillé")
    assert config.matches("Testburg-Nord (hybrid)")
    assert not config.matches("Examplevillewest")  # not a whole word
    assert not config.matches("Testburg")  # the whole name is needed
    assert not config.matches("") and not config.matches(None)
    assert not private.parse("").matches("Exampleville")  # no places: nothing matches


@pytest.mark.parametrize(
    "text",
    [
        "surprise = 1",
        'places = "Exampleville"',
        "places = [1]",
        'places = [" "]',
        "places = []\n[[employer]]\nname = 'A'\nats = 'fake'\nboard_id = 'a'\n",  # no places
        'places = ["X"]\n[[employer]]\nname = "A"\nats = "fake"\n',  # no board_id
        'places = ["X"]\n[[employer]]\nname = "A"\nats = "fake"\nboard_id = "a"\nprivate = true\n',
        "places = [",
    ],
)
def test_invalid_files_are_refused_without_quoting_them(text):
    with pytest.raises(private.PrivateConfigError) as error:
        private.parse(text)
    assert "Exampleville" not in str(error.value)  # the file's text is never quoted


def test_the_variable_decides(tmp_path):
    assert private.from_env({}) is None and private.from_env({private.ENV_VAR: " "}) is None
    path = write(tmp_path, CONFIG)
    config = private.from_env({private.ENV_VAR: str(path)})
    assert config.places == ("Exampleville", "Testburg Nord") and len(config.employers) == 1
    with pytest.raises(private.PrivateConfigError, match="cannot be read"):
        private.from_env({private.ENV_VAR: str(tmp_path / "missing.toml")})


def test_filter_read_keeps_matches_and_closes_what_moved():
    config = private.parse('places = ["Exampleville"]')
    read = BoardRead(
        postings=[post("a", "Exampleville"), post("b", "Elsewhere")],
        seen_ids={"a", "b", "c"},
        close_ids={"z"},
    )
    out = private.filter_read(read, config)
    assert [p.source_job_id for p in out.postings] == ["a"]
    assert out.seen_ids == {"a", "c"}  # c was listed but not re-read: it stays open
    assert out.close_ids == {"z", "b"}


def test_the_parameter_is_unknown_unless_the_api_allows_it():
    with pytest.raises(search.SearchError, match="unknown parameter 'include_private'"):
        params.parse([("include_private", "1")])
    assert params.parse([("include_private", "1")], allow_private=True).filters.include_private
    assert not params.parse([], allow_private=True).filters.include_private


def test_the_builder_cuts_private_postings_in_every_mode_unless_asked():
    for f in (
        search.Filters(),
        search.Filters(query="x"),
        search.Filters(query="x", mode="meaning", model="m"),
    ):
        sql, _ = search.build(f, [0.0])
        assert "NOT p.private" in sql
        sql, _ = search.build(replace(f, include_private=True), [0.0])
        assert "NOT p.private" not in sql
    assert "NOT p.private" in search.build_evidence([1])[0]
    assert "NOT p.private" not in search.build_evidence([1], include_private=True)[0]


def test_a_private_row_is_never_a_duplicate_of_a_public_one():
    rows = [
        {"employer_id": 1, "title": "Same", "id": 1, "private": False},
        {"employer_id": 1, "title": "Same", "id": 2, "private": True},
        {"employer_id": 1, "title": "Same", "id": 3, "private": False},
    ]
    groups = [(r["id"], [d["id"] for d in dups]) for r, dups in group_rows(rows)]
    assert groups == [(1, [3]), (2, [])]


def test_a_scout_profile_cannot_ask_for_private_postings():
    text = 'summary = "x"\n[filters]\ninclude_private = true\n'
    with pytest.raises(scout_profile.ProfileError, match="unknown key filters.include_private"):
        scout_profile.parse(text)
    assert not scout_profile.parse('summary = "x"').filters.include_private


# ---------- the flag rule ----------


@pytest.fixture
def seed(conn):
    return Seed(conn)


def second_employer(conn, name=PRIVATE_EMPLOYER, extra='{"private": true}', board_id="hidden"):
    return conn.execute(
        "INSERT INTO employers (name, ats, board_id, extra) VALUES (%s, 'fake', %s, %s) "
        "RETURNING id",
        (name, board_id, extra),
    ).fetchone()[0]


def set_posting(conn, pid, location, flag=False):
    conn.execute(
        "UPDATE postings SET location_raw = %s, private = %s WHERE id = %s",
        (location, flag, pid),
    )


@pytest.mark.db
def test_flags_fail_closed(conn, seed):
    config = private.parse('places = ["Exampleville"]')
    named = seed.add(title="named")  # a place, no Swiss or remote wording: becomes private
    remote = seed.add(title="remote")  # a place, but remote wording: public
    stray = seed.add(title="stray")  # private, now matches nothing: stays private
    swiss = seed.add(title="swiss")  # private, now publicly eligible: public again
    plain = seed.add(title="plain")  # nothing to do with the places: public
    closed = seed.add(title="closed", closed=True)
    set_posting(conn, named, "Exampleville, XX")
    set_posting(conn, remote, "Exampleville / Remote")
    set_posting(conn, stray, "Elsewhere, YY", True)
    set_posting(conn, swiss, "Zürich, Switzerland", True)
    set_posting(conn, plain, "Elsewhere, YY")
    set_posting(conn, closed, "Exampleville, XX")
    hidden = second_employer(conn)
    seed.emp = hidden
    owned = seed.add(title="owned")  # at a private employer: private, even if eligible
    set_posting(conn, owned, "Zürich, Switzerland")

    result = private.refresh_flags(conn, config)
    assert (result.set_private, result.set_public) == (2, 1)

    def flag(pid):
        return conn.execute("SELECT private FROM postings WHERE id = %s", (pid,)).fetchone()[0]

    assert [flag(p) for p in (named, remote, stray, swiss, plain, closed, owned)] == [
        True, False, True, False, False, False, True,
    ]  # fmt: skip
    # Without any place nothing is ever cleared or set, except by the employer's flag.
    again = private.refresh_flags(conn, private.parse(""))
    assert (again.set_private, again.set_public) == (0, 0)
    assert [flag(p) for p in (named, stray, swiss, owned)] == [True, True, False, True]


@pytest.mark.db
def test_a_private_employer_that_became_public_clears_only_eligible_postings(conn, seed):
    old = seed.add(title="old")
    kept = seed.add(title="kept")
    set_posting(conn, old, "Zürich, Switzerland", True)
    set_posting(conn, kept, "Exampleville, XX", True)  # the employer is public now
    private.refresh_flags(conn, private.parse('places = ["Exampleville"]'))
    assert flags(conn) == {"1": False, "2": True}


@pytest.mark.db
def test_the_migration_can_be_repeated(conn):
    sql = (Path(__file__).parents[1] / "migrations" / "013_private_postings.sql").read_text()
    conn.execute(sql)
    conn.execute(sql)
    assert conn.execute(
        "SELECT column_default FROM information_schema.columns "
        "WHERE table_schema = 'test_jobfacts' AND table_name = 'postings' "
        "AND column_name = 'private'"
    ).fetchone() == ("false",)


@pytest.mark.db
def test_extraction_takes_relevant_postings_that_are_eligible_or_private(conn, seed):
    plain = seed.add(title="plain")  # relevant, nothing eligible about it
    swiss = seed.add(title="swiss")
    hidden = seed.add(title="hidden")
    unscored = seed.add(title="unscored", relevant=False)
    unscored_private = seed.add(title="unscored private", relevant=False)
    set_posting(conn, swiss, "Zürich, Switzerland")
    set_posting(conn, hidden, "Exampleville, XX", True)
    set_posting(conn, unscored_private, "Exampleville, XX", True)
    assert plain and unscored
    assert extract_run.eligible_ids(conn) == [swiss, hidden]


@pytest.mark.db
def test_no_relevant_posting_means_nothing_to_extract(conn, seed):
    pid = seed.add(relevant=False)
    set_posting(conn, pid, "Zürich, Switzerland")
    assert extract_run.eligible_ids(conn) == []


# ---------- collecting ----------


def run_collect(conn, tmp_path, fetch, *board_ids):
    boards = [("Public Corp", b) for b in board_ids] or [("Public Corp", "public")]
    return collect(conn, fetchers={"fake": fetch}, employers_file=public_file(tmp_path, *boards))


@pytest.fixture
def with_config(monkeypatch, tmp_path):
    path = write(tmp_path, CONFIG)
    monkeypatch.setenv(private.ENV_VAR, str(path))
    return path


@pytest.mark.db
def test_a_private_employer_keeps_only_postings_in_the_places(conn, tmp_path, with_config):
    seen_extra = {}

    def fetch(client, board_id, extra):
        seen_extra[board_id] = extra
        return [post(f"{board_id}-in", "Exampleville, XX"), post(f"{board_id}-out", "Elsewhere")]

    s = run_collect(conn, tmp_path, fetch)
    assert s.boards_ok == 2 and s.counts.new == 3
    assert flags(conn) == {"public-in": False, "public-out": False, "hidden-in": True}
    stored = conn.execute("SELECT name, extra FROM employers WHERE board_id = 'hidden'").fetchone()
    assert stored == (PRIVATE_EMPLOYER, {"private": True})  # no place is written to the database
    assert (
        callable(seen_extra["hidden"]["place_filter"])
        and "place_filter" not in seen_extra["public"]
    )


@pytest.mark.db
def test_the_empty_answer_guard_and_closing_work_on_the_unfiltered_read(
    conn, tmp_path, with_config
):
    answers = iter(
        [
            [post("a", "Exampleville"), post("b", "Elsewhere")],
            [],  # a silent board: a glitch, nothing closes
            [post("b", "Elsewhere")],  # an answer with no posting in the places: a normal result
            [post("a", "Exampleville")],  # it is back, and reopens
        ]
    )

    def fetch(client, board_id, extra):
        return next(answers) if board_id == "hidden" else [post("p", "Elsewhere")]

    run_collect(conn, tmp_path, fetch)
    assert states(conn)["a"] is False
    s = run_collect(conn, tmp_path, fetch)
    assert s.boards_failed == 1 and states(conn)["a"] is False
    s = run_collect(conn, tmp_path, fetch)
    assert s.boards_failed == 0 and states(conn)["a"] is True and "b" not in states(conn)
    run_collect(conn, tmp_path, fetch)
    assert states(conn)["a"] is False and flags(conn)["a"] is True


@pytest.mark.db
def test_an_incremental_board_closes_a_stored_posting_that_moved(conn, tmp_path, monkeypatch):
    path = write(
        tmp_path,
        'places = ["Exampleville"]\n[[employer]]\nname = "Slow Works"\nats = "inc"\n'
        'board_id = "slow"\n',
    )
    monkeypatch.setenv(private.ENV_VAR, str(path))
    reads = iter(
        [
            BoardRead(postings=[post("a", "Exampleville")], seen_ids={"a", "x"}),
            # "a" changed and names another place; the board lists it, and "x" (outside the
            # places, never stored) as before
            BoardRead(postings=[post("a", "Elsewhere")], seen_ids={"a", "x"}, close_missing=False),
        ]
    )
    known_seen = []

    def fetch(client, board_id, extra, known=None):
        known_seen.append(dict(known))
        return next(reads)

    fetch.incremental = True

    def plain(client, board_id, extra):
        return []

    employers = public_file(tmp_path, ("Public Corp", "public"))
    fetchers = {"inc": fetch, "fake": plain}
    collect(conn, fetchers=fetchers, employers_file=employers)
    assert states(conn) == {"a": False} and flags(conn) == {"a": True}
    collect(conn, fetchers=fetchers, employers_file=employers)
    assert states(conn) == {"a": True}  # it is no longer in seen_ids, so it closes
    assert list(known_seen[0]) == [] and list(known_seen[1]) == ["a"]


@pytest.mark.db
def test_the_public_board_wins_a_duplicate_without_case(conn, tmp_path, with_config):
    def fetch(client, board_id, extra):
        return [post(f"{board_id}-in", "Exampleville"), post(f"{board_id}-out", "Elsewhere")]

    # the same board in employers.toml, with other letter case
    s = collect(
        conn, fetchers={"fake": fetch}, employers_file=public_file(tmp_path, ("Public", "Hidden"))
    )
    assert s.boards_ok == 1
    rows = conn.execute("SELECT name, board_id, extra FROM employers").fetchall()
    assert rows == [("Public", "Hidden", {})]  # one employer, public
    assert flags(conn) == {"Hidden-in": False, "Hidden-out": False}  # nothing was dropped


@pytest.mark.db
def test_an_active_scout_board_wins_over_the_private_file(conn, tmp_path, with_config):
    exploration = conn.execute(
        "INSERT INTO scout_explorations (provider, model) VALUES ('p', 'm') RETURNING id"
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO scout_boards (exploration_id, name, ats, board_id, reason, postings_seen, "
        "swiss_seen) VALUES (%s, 'Scouted', 'fake', 'HIDDEN', 'r', 1, 1)",
        (exploration,),
    )
    conn.commit()
    collect(conn, fetchers={"fake": lambda c, b, e: []}, employers_file=public_file(tmp_path))
    assert conn.execute("SELECT name, extra FROM employers WHERE active").fetchall() == [
        ("Scouted", {})
    ]


@pytest.mark.db
def test_a_broken_file_changes_nothing(conn, tmp_path, monkeypatch):
    def fetch(client, board_id, extra):
        return [post("a", "Elsewhere")]

    employers = public_file(tmp_path, ("Public Corp", "public"))
    collect(conn, fetchers={"fake": fetch}, employers_file=employers)
    conn.execute("UPDATE postings SET private = true")
    conn.commit()
    before = conn.execute("SELECT count(*) FROM collection_runs").fetchone()[0]
    # the public file lists nothing now: a normal run would deactivate the employer and close
    empty = write(tmp_path, "employer = []\n", "none.toml")
    for path in (tmp_path / "gone.toml", write(tmp_path, "places = [", "bad.toml")):
        monkeypatch.setenv(private.ENV_VAR, str(path))
        with pytest.raises(private.PrivateConfigError):
            collect(conn, fetchers={"fake": fetch}, employers_file=empty)
        with pytest.raises(private.PrivateConfigError):
            private.refresh_from_env(conn)
        with pytest.raises(private.PrivateConfigError):
            daily._private(conn, {})
    assert conn.execute("SELECT count(*) FROM collection_runs").fetchone()[0] == before
    assert conn.execute("SELECT active FROM employers").fetchall() == [(True,)]
    assert states(conn) == {"a": False} and flags(conn) == {"a": True}


@pytest.mark.db
def test_without_the_variable_nothing_changes(conn, tmp_path, capsys):
    def fetch(client, board_id, extra):
        return [post("a", "Exampleville, XX"), post("b", "Zürich, Switzerland")]

    employers = public_file(tmp_path, ("Public Corp", "public"))
    s = collect(conn, fetchers={"fake": fetch}, employers_file=employers)
    assert s.counts.new == 2 and private.refresh_from_env(conn) is None
    daily._private(conn, {})
    assert "off" in capsys.readouterr().out
    assert flags(conn) == {"a": False, "b": False}
    assert conn.execute("SELECT extra FROM employers").fetchall() == [({},)]


@pytest.mark.db
def test_switching_the_file_off_closes_private_boards_like_any_removed_employer(
    conn, tmp_path, monkeypatch, with_config
):
    def fetch(client, board_id, extra):
        return [post(f"{board_id}-1", "Exampleville")]

    employers = public_file(tmp_path, ("Public Corp", "public"))
    collect(conn, fetchers={"fake": fetch}, employers_file=employers)
    monkeypatch.delenv(private.ENV_VAR)
    collect(conn, fetchers={"fake": fetch}, employers_file=employers)
    assert states(conn) == {"public-1": False, "hidden-1": True}


@pytest.mark.db
def test_the_daily_step_flags_the_postings_and_runs_before_scoring(conn, seed, with_config, capsys):
    pid = seed.add(title="named")
    set_posting(conn, pid, "Testburg Nord, XX")
    daily._private(conn, {})
    assert "private places: 1 flagged, 0 cleared" in capsys.readouterr().out
    assert conn.execute("SELECT private FROM postings").fetchone()[0] is True
    import inspect

    steps = re.findall(r'\("(\w+)", _\w+\)', inspect.getsource(daily._work))
    assert steps.index("collect") < steps.index("private") < steps.index("relevance")


# ---------- readers that can skip pages early ----------


def test_workday_reads_only_pages_that_name_a_place():
    from test_workday import EXTRA, Site, limiter, page, u

    config = private.parse('places = ["Exampleville"]')
    site = Site(
        [(u("Exampleville", "A_R-1"), None), (u("Bern", "B_R-2"), None)],
        {u("Exampleville", "A_R-1"): page(locality="Exampleville"), u("Bern", "B_R-2"): page()},
    )
    extra = {**EXTRA, "place_filter": config.matches, "prefilter": False}
    read = workday.fetch(site.client(), "acme", extra, None, limiter())
    assert [p.source_job_id for p in read.postings] == ["R-1"]
    assert read.seen_ids == {"R-1"} and read.close_ids == {"R-2"} and read.listed == 2
    assert u("Bern", "B_R-2") not in site.requests


def test_smartrecruiters_skips_the_detail_request_outside_the_places(monkeypatch):
    urls = []

    def fake_get_json(client, url):
        urls.append(url)
        if "/postings?" in url:
            items = [
                {"id": "j1", "name": "T", "location": {"city": "Exampleville", "country": "xx"}},
                {"id": "j2", "name": "T", "location": {"city": "Elsewhere", "country": "yy"}},
            ]
            return {"totalFound": 2, "content": items}
        return {}

    monkeypatch.setattr(smartrecruiters, "get_json", fake_get_json)
    config = private.parse('places = ["Exampleville"]')
    read = smartrecruiters.fetch(None, "acme", {"place_filter": config.matches})
    assert [p.source_job_id for p in read.postings] == ["j1"] and read.listed == 2
    assert not any(u.endswith("/j2") for u in urls) and any(u.endswith("/j1") for u in urls)


# ---------- every surface ----------


def add_private(conn, seed, title=PRIVATE_TITLE, at_public_employer=False):
    """One relevant, extracted, private posting (of a private employer unless told otherwise)."""
    public = seed.emp
    if not at_public_employer:
        seed.emp = second_employer(conn)
    pid = seed.add(title=title, desc="We build machine learning in Exampleville.")
    conn.execute("UPDATE postings SET private = true WHERE id = %s", (pid,))
    seed.emp = public
    return pid


PATHS = [
    "/",
    "/?query=wrangler",
    "/?query=machine&evidence=1",
    "/search?query=wrangler",
    "/search?query=machine",
    "/api/search",
    "/api/search?query=wrangler&evidence=1",
    "/api/search?mode=words&query=machine&limit=100",
    "/runs",
    "/scout",
    "/api/scout",
    "/health",
]


@pytest.mark.db
def test_private_postings_are_on_no_page_and_no_default_answer(conn, seed):
    seed.add(title=PUBLIC_TITLE, desc="We build machine learning.")
    private_id = add_private(conn, seed)
    twin = add_private(conn, seed, title=PUBLIC_TITLE, at_public_employer=True)
    run = store.start_run(conn, "prov", "model-x")
    for pid in (private_id, twin):
        hit = search.Hit(pid, "t", "e", "u", "", "", [], [], "", "", "", "", "", None, 0.0)
        candidate = gather.Candidate(hit, "h", posting_text())
        store.save_item(conn, run, candidate, "k", Verdict("strong", "Fits.", ["q"], 1, 2))
    conn.execute("INSERT INTO daily_runs (status, warnings) VALUES ('ok', 'embedding skipped')")
    conn.commit()

    client = make_client(conn)
    answers = {path: client.get(path, headers=basic()) for path in PATHS}
    for path, r in answers.items():
        assert r.status_code == 200, path
        assert PRIVATE_TITLE not in r.text and PRIVATE_EMPLOYER not in r.text, path
        assert "Exampleville" not in r.text, path
    api = answers["/api/search"].json()
    assert api["total"] == 1 and [h["title"] for h in api["results"]] == [PUBLIC_TITLE]
    assert api["results"][0]["private"] is False and api["results"][0]["duplicates"] == []
    assert answers["/health"].json()["open_postings"] == 1
    assert PUBLIC_TITLE in answers["/"].text
    assert not any(answers["/api/scout"].json()["groups"].values())  # both verdicts are private
    assert store.list_items(conn) == [] and store.list_items_to_show(conn) == []

    # The scout does not read them either.
    profile = scout_profile.parse('summary = "x"\n[run]\nnew_days = 30\n')
    judged = gather.gather(conn, profile, "other-key")
    assert [c.hit.title for c in judged] == [PUBLIC_TITLE]


@pytest.mark.db
def test_the_api_returns_private_postings_only_on_request_and_with_a_password(conn, seed):
    seed.add(title=PUBLIC_TITLE, desc="We build machine learning.")
    add_private(conn, seed)
    client = make_client(conn)
    r = client.get("/api/search?include_private=1&mode=words", headers=basic())
    assert r.status_code == 200
    by_title = {h["title"]: h for h in r.json()["results"]}
    assert by_title[PRIVATE_TITLE]["private"] is True and by_title[PUBLIC_TITLE]["private"] is False
    assert by_title[PRIVATE_TITLE]["employer"] == PRIVATE_EMPLOYER
    r = client.get("/api/search?include_private=1&evidence=1&query=machine", headers=basic())
    assert PRIVATE_TITLE in r.text
    ask = client.get("/api/search?include_private=0&mode=words", headers=basic())
    assert [h["title"] for h in ask.json()["results"]] == [PUBLIC_TITLE]
    # The pages do not know the parameter.
    for path in ("/?include_private=1", "/search?include_private=1&query=x"):
        r = client.get(path, headers=basic())
        assert r.status_code == 400 and "include_private" in r.text, path
        assert PRIVATE_TITLE not in r.text


@pytest.mark.db
def test_without_a_password_the_api_refuses_to_include_private_postings(conn, seed):
    seed.add(title=PUBLIC_TITLE)
    add_private(conn, seed)
    open_app = webapp.create_app(connection_source=lambda: contextlib.nullcontext(conn), auth=False)
    client = TestClient(open_app, raise_server_exceptions=False)
    for value in ("1", "0", "true", ""):
        r = client.get(f"/api/search?include_private={value}")
        assert r.status_code == 403 and PRIVATE_TITLE not in r.text, value
    plain = client.get("/api/search?mode=words")
    assert plain.status_code == 200 and PRIVATE_TITLE not in plain.text
    assert PASSWORD  # the same request with the password is answered (test above)


@pytest.mark.db
def test_the_command_line_hides_them_unless_asked(conn, seed, monkeypatch, capsys):
    seed.add(title=PUBLIC_TITLE)
    add_private(conn, seed)

    def run(*argv):
        return cli_search(conn, monkeypatch, capsys, None, "--mode", "words", *argv)

    code, out, _ = run("--json")
    assert code == 0 and [r["title"] for r in json.loads(out)["results"]] == [PUBLIC_TITLE]
    code, out, _ = run("--json", "--include-private")
    results = {r["title"]: r["private"] for r in json.loads(out)["results"]}
    assert results == {PUBLIC_TITLE: False, PRIVATE_TITLE: True}
    assert "[private]" in run("--include-private")[1] and "[private]" not in run()[1]


@pytest.mark.db
def test_the_scout_does_not_tell_the_model_about_private_employers(conn, seed):
    from jobfacts.scout import explore

    second_employer(conn)
    message = explore._first_message(conn, scout_profile.parse('summary = "x"'))
    assert "Acme" in message and PRIVATE_EMPLOYER not in message


@pytest.mark.db
def test_the_warnings_do_not_count_private_postings(conn, seed):
    add_private(conn, seed)
    conn.execute("UPDATE relevance SET spec_version = 'old'")
    assert search.stale_relevance_count(conn) == 0
    assert search.stale_relevance_count(conn, include_private=True) == 1
    assert search.stale_embedding_count(conn, "mistral-embed") == 0
    assert search.stale_embedding_count(conn, "mistral-embed", include_private=True) == 1


# ---------- regressions found in review ----------


@pytest.mark.db
def test_moving_a_public_board_to_private_flags_all_its_postings_at_once(conn, tmp_path):
    employer = second_employer(conn, name="Was Public", extra="{}", board_id="hidden")
    for job_id, closed in (("open", False), ("shut", True)):
        conn.execute(
            "INSERT INTO postings (employer_id, source_job_id, url, title, content_hash, "
            "closed_at) VALUES (%s, %s, 'u', 't', 'h', CASE WHEN %s THEN now() END)",
            (employer, job_id, closed),
        )
    conn.commit()
    config = private.parse(CONFIG)
    collect_store.load_employers(conn, public_file(tmp_path), config)  # no refresh in between
    assert flags(conn) == {"open": True, "shut": True}


@pytest.mark.db
def test_closed_postings_of_a_private_employer_are_flagged_and_leave_the_scout(conn, seed):
    seed.emp = second_employer(conn)
    pid = seed.add(title=PRIVATE_TITLE, closed=True)
    run = store.start_run(conn, "prov", "model-x")
    hit = search.Hit(pid, "t", "e", "u", "", "", [], [], "", "", "", "", "", None, 0.0)
    store.save_item(
        conn, run, gather.Candidate(hit, "h", posting_text()), "k", Verdict("strong", "x", [], 1, 2)
    )
    conn.commit()
    assert len(store.list_items(conn)) == 1  # not flagged yet: shown
    private.refresh_flags(conn, private.parse(""))
    assert conn.execute("SELECT private FROM postings").fetchone()[0] is True
    assert store.list_items(conn) == [] and store.list_items_to_show(conn) == []


@pytest.mark.db
def test_scout_boards_of_private_employers_are_not_listed_or_told_to_the_model(conn):
    from jobfacts.scout import explore

    second_employer(conn, name=PRIVATE_EMPLOYER, board_id="hidden")
    exploration = store.start_exploration(conn, "p", "m")
    for name, board_id in (("Hidden Scouted", "HIDDEN"), ("Other Scouted", "other")):
        store.add_board(
            conn, exploration, name=name, ats="fake", board_id=board_id, extra={}, reason="r",
            postings_seen=1, swiss_seen=1, sample_titles=[],
        )  # fmt: skip
    conn.execute("UPDATE scout_boards SET status = 'removed'")
    conn.commit()
    assert [b["name"] for b in store.list_boards(conn)] == ["Other Scouted"]
    message = explore._first_message(conn, scout_profile.parse('summary = "x"'))
    assert "Other Scouted" in message and "Hidden" not in message


def sr_items(*cities):
    return [
        {"id": f"j{i}", "name": "T", "location": {"city": c, "country": "xx"}}
        for i, c in enumerate(cities)
    ]


@pytest.mark.db
def test_smartrecruiters_private_board_closes_what_left_the_places(conn, tmp_path, monkeypatch):
    path = write(
        tmp_path,
        'places = ["Exampleville"]\n[[employer]]\nname = "Sr Works"\nats = "smartrecruiters"\n'
        'board_id = "srworks"\n',
    )
    monkeypatch.setenv(private.ENV_VAR, str(path))
    listing = {"items": sr_items("Exampleville", "Elsewhere")}

    def fake_get_json(client, url):
        if "/postings?" in url:
            return {"totalFound": len(listing["items"]), "content": listing["items"]}
        return {}

    monkeypatch.setattr(smartrecruiters, "get_json", fake_get_json)
    fetchers = {"smartrecruiters": smartrecruiters.fetch}
    employers = public_file(tmp_path)
    s = collect(conn, fetchers=fetchers, employers_file=employers)
    assert s.boards_ok == 1 and states(conn) == {"j0": False}
    listing["items"] = sr_items("Elsewhere")  # the last in-place posting left the places
    s = collect(conn, fetchers=fetchers, employers_file=employers)
    assert (s.boards_ok, s.boards_failed, s.counts.closed) == (1, 0, 1)
    assert states(conn) == {"j0": True}


@pytest.mark.db
def test_smartrecruiters_empty_answer_guard_still_holds_for_private_boards(
    conn, tmp_path, monkeypatch
):
    path = write(
        tmp_path,
        'places = ["Exampleville"]\n[[employer]]\nname = "Sr Works"\nats = "smartrecruiters"\n'
        'board_id = "srworks"\n',
    )
    monkeypatch.setenv(private.ENV_VAR, str(path))
    listing = {"items": sr_items("Exampleville")}

    def fake_get_json(client, url):
        if "/postings?" in url:
            return {"totalFound": len(listing["items"]), "content": listing["items"]}
        return {}

    monkeypatch.setattr(smartrecruiters, "get_json", fake_get_json)
    fetchers = {"smartrecruiters": smartrecruiters.fetch}
    employers = public_file(tmp_path)
    collect(conn, fetchers=fetchers, employers_file=employers)
    listing["items"] = []
    s = collect(conn, fetchers=fetchers, employers_file=employers)
    assert s.boards_failed == 1 and states(conn) == {"j0": False}


def test_workday_private_board_closes_a_stored_id_that_left_the_places():
    from test_workday import EXTRA, Site, limiter, u

    config = private.parse('places = ["Exampleville"]')
    extra = {**EXTRA, "place_filter": config.matches}
    # R-1 is stored; its sitemap URL now names another place
    site = Site([(u("Elsewhere", "A_R-1"), "2026-12-01")], {})
    known = {"R-1": "2026-11-01"}
    read = workday.fetch(site.client(), "acme", extra, known, limiter())
    assert "R-1" not in read.seen_ids and "R-1" in read.close_ids
    assert read.listed == 1 and read.postings == []
    # a public board keeps its old behaviour: skipped by the prefilter, but still listed
    public = workday.fetch(site.client(), "acme", EXTRA, known, limiter())
    assert "R-1" in public.seen_ids and "R-1" not in public.close_ids


@pytest.mark.db
def test_workday_private_board_with_no_page_in_a_place_is_a_normal_read(
    conn, tmp_path, monkeypatch
):
    from test_workday import EXTRA, Site, limiter, u

    path = write(
        tmp_path,
        'places = ["Exampleville"]\n[[employer]]\nname = "Wd Works"\nats = "workday"\n'
        'board_id = "acme"\nwd = "wd3"\nsite = "Careers"\n',
    )
    monkeypatch.setenv(private.ENV_VAR, str(path))
    conn.execute(
        "INSERT INTO employers (name, ats, board_id, extra) VALUES ('Wd Works', 'workday', "
        "'acme', %s)",
        (json.dumps({**EXTRA, "private": True}),),
    )
    employer = conn.execute("SELECT id FROM employers").fetchone()[0]
    conn.execute(
        "INSERT INTO postings (employer_id, source_job_id, url, title, content_hash, "
        "source_version) VALUES (%s, 'R-1', 'u', 't', 'h', '2026-11-01')",
        (employer,),
    )
    conn.commit()
    site = Site([(u("Elsewhere", "A_R-1"), "2026-12-01")], {})

    def fetch(client, board_id, extra, known=None, known_urls=None):
        return workday.fetch(site.client(), board_id, extra, known, limiter(), known_urls)

    fetch.incremental = True
    fetch.checks_gone = True
    s = collect(conn, fetchers={"workday": fetch}, employers_file=public_file(tmp_path))
    assert (s.boards_ok, s.boards_failed) == (1, 0) and states(conn) == {"R-1": True}


@pytest.mark.db
def test_the_explorer_tells_the_model_nothing_about_a_private_board(conn):
    from test_scout_explore import (
        add_args,
        calls_reply,
        final_reply,
        good,
        probe_args,
        run_explorer,
        scout_board_rows,
        tool_outputs,
    )

    second_employer(conn, name=PRIVATE_EMPLOYER, board_id="hidden")
    conn.execute("UPDATE employers SET ats = 'greenhouse'")
    conn.commit()
    replies = [
        calls_reply(
            ("probe_board", probe_args("greenhouse", "Hidden")),
            ("add_board", add_args("greenhouse", "hidden")),
        ),
        final_reply(),
    ]
    _, chat, prober = run_explorer(conn, replies, [good("greenhouse", "hidden")])
    probed, added = tool_outputs(chat)
    assert probed == {"exists": False, "error": "not available"}
    assert added == {"added": False, "why": "not available"}
    assert prober.calls == [] and scout_board_rows(conn) == []
    assert PRIVATE_EMPLOYER not in json.dumps(chat.calls, default=str)
