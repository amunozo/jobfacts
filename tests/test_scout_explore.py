"""Step 4 of the scout: the explorer's tools, the agent loop, its storage, the collector hook,
the command line, the page and the daily step. No network: the chat model, the search and the
board reads are fakes. All company names and board ids are invented."""

import contextlib
import copy
import datetime as dt
import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from jobfacts import cli, daily, db
from jobfacts.collect import store as collect_store
from jobfacts.collect.posting import BoardRead, Posting
from jobfacts.scout import explore, probe, providers, store, websearch
from jobfacts.scout import profile as scout_profile
from jobfacts.scout.explore import Explorer
from jobfacts.scout.probe import Probe, valid_board_id
from jobfacts.scout.profile import ExploreLimits, ProfileError
from jobfacts.scout.websearch import BraveSearch, SearchError, SearchResult
from test_scout import SUMMARY, profile_for, use_database, write_profile
from test_scout_web import HOSTILE, add_item
from test_search import Seed
from test_web import basic, make_client

# ---------- fakes ----------


def tool_call(name, arguments, call_id):
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments)
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=arguments))


def calls_reply(*calls, content=None, usage=(100, 50)):
    """A model reply with tool calls: each call is (name, arguments) or (name, arguments, id)."""
    made = [tool_call(c[0], c[1], c[2] if len(c) > 2 else f"call_{i}") for i, c in enumerate(calls)]
    return SimpleNamespace(content=content, tool_calls=made, usage=usage)


def final_reply(text="Nothing more to add.", usage=(100, 50)):
    return SimpleNamespace(content=text, tool_calls=None, usage=usage)


class FakeChat:
    """Returns the queued replies in order (an Exception in the queue is raised) and records
    the keyword arguments of each call, with `messages` copied at call time."""

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append({**kwargs, "messages": copy.deepcopy(kwargs["messages"])})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if hasattr(reply, "choices"):  # a whole response, sent as it is (malformed replies)
            return reply
        usage = reply.usage
        message = SimpleNamespace(content=reply.content, tool_calls=reply.tool_calls)
        counted = None if usage is None else SimpleNamespace(
            prompt_tokens=usage[0], completion_tokens=usage[1]
        )  # fmt: skip
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=counted)


class FakeProber:
    def __init__(self, boards=()):
        self.boards = {(p.ats, p.board_id): p for p in boards}
        self.calls = []

    def __call__(self, ats, board_id):
        self.calls.append((ats, board_id))
        return self.boards.get((ats, board_id)) or Probe(ats, board_id, False, error="HTTP 404")


class FakeSearcher:
    def __init__(self, results=None, error=None):
        self.results, self.error, self.queries = results or [], error, []

    def search(self, query):
        self.queries.append(query)
        if self.error:
            raise self.error
        return self.results


def good(ats="greenhouse", board_id="acme", postings=12, swiss=3):
    sample = [f"Role {i} | Zürich, Switzerland" for i in range(swiss)] + ["Other | Berlin"]
    return Probe(ats, board_id, True, postings, swiss, sample)


def add_args(ats="greenhouse", board_id="acme", name="Acme AG", reason="Builds data tools."):
    return {"ats": ats, "board_id": board_id, "name": name, "reason": reason}


def probe_args(ats="greenhouse", board_id="acme"):
    return {"ats": ats, "board_id": board_id}


def run_explorer(conn, replies, boards=(), searcher=None, limits=None, params=None, profile=None):
    chat = FakeChat(replies)
    prober = FakeProber(boards)
    profile = profile or profile_for()
    if limits is not None:
        profile = replace(profile, explore=limits)
    explorer = Explorer(chat, "model-x", params, searcher, prober)
    result = explore.explore(conn, profile, explorer, "prov")
    return result, chat, prober


def tool_outputs(chat):
    """The parsed content of every tool message the model saw by its last call."""
    return [json.loads(m["content"]) for m in chat.calls[-1]["messages"] if m["role"] == "tool"]


def add_answer(conn, probes, add=None, limits=None, extra_replies=()):
    """Probe then add one board (in two steps); return add_board's answer."""
    ats, board_id = (add or add_args())["ats"], (add or add_args())["board_id"]
    replies = [
        calls_reply(("probe_board", probe_args(ats, board_id))),
        calls_reply(("add_board", add or add_args())),
        final_reply(),
    ]
    _, chat, _ = run_explorer(conn, replies, probes, limits=limits)
    return tool_outputs(chat)[-1]


def scout_board_rows(conn):
    return conn.execute(
        "SELECT name, ats, board_id, extra, reason, postings_seen, swiss_seen, sample_titles, "
        "status FROM scout_boards ORDER BY id"
    ).fetchall()


def add_employer(conn, name, ats, board_id, active=True):
    conn.execute(
        "INSERT INTO employers (name, ats, board_id, active) VALUES (%s,%s,%s,%s)",
        (name, ats, board_id, active),
    )


# ---------- probe: board ids ----------


@pytest.mark.parametrize("ats", ["greenhouse", "lever", "ashby", "smartrecruiters", "workable"])
@pytest.mark.parametrize(
    ("board_id", "ok"),
    [
        ("acme", True),
        ("Acme_Corp-2", True),
        ("A", True),
        ("a" * 63, True),
        ("a" * 64, False),
        ("", False),
        ("a/b", False),
        ("a.b", True),
        ("acme.ai", True),
        ("Acme.Labs.2", True),
        ("a" * 30 + "." + "b" * 32, True),
        ("a" * 31 + "." + "b" * 32, False),
        (".acme", False),
        ("acme.", False),
        ("a..b", False),
        (".", False),
        ("..", False),
        ("../x", False),
        ("x?y", False),
        ("x#y", False),
        ("a:b", False),
        ("a b", False),
        ("a%2fb", False),
        ("a%2e", False),
        ("a@b", False),
        ("-acme", False),
        ("_acme", False),
        ("acme-", True),  # as before the dot was allowed: real boards end like this
        ("acme_", True),
        ("acme.-", True),
        ("acme-.", False),
    ],
)
def test_valid_board_id_for_ats_that_put_it_in_the_path(ats, board_id, ok):
    assert valid_board_id(ats, board_id) is ok


@pytest.mark.parametrize("ats", ["recruitee", "personio", "teamtailor"])
@pytest.mark.parametrize(
    ("board_id", "ok"),
    [
        ("acme", True),
        ("acme-corp2", True),
        ("a", True),
        ("a" * 63, True),
        ("a" * 64, False),
        ("", False),
        ("Acme", False),
        ("acme_corp", False),
        ("a/b", False),
        ("a.b", False),
        ("acme.ai", False),
        ("../x", False),
        ("x?y", False),
        ("x#y", False),
        ("a:b", False),
        ("a b", False),
        ("a%2fb", False),
        ("a@b", False),
        ("-acme", False),
        ("acme-", False),
    ],
)
def test_valid_board_id_for_ats_that_put_it_in_the_host_name(ats, board_id, ok):
    assert valid_board_id(ats, board_id) is ok


def test_valid_board_id_rejects_unknown_ats_and_non_strings():
    assert not valid_board_id("nope", "acme") and not valid_board_id("workday", "acme")
    assert not valid_board_id("greenhouse", None)


def test_probe_ats_is_every_board_but_workday():
    from jobfacts.collect.boards import BOARDS

    assert "workday" in BOARDS and "workday" not in probe.PROBE_ATS
    assert set(probe.PROBE_ATS) == set(BOARDS) - {"workday"}
    assert set(probe.HOST_ATS) <= set(probe.PROBE_ATS)


# ---------- probe: reading a board ----------


def posting(title, place, n=1):
    return Posting(f"id{n}", f"https://x.test/{n}", title, place)


def fetcher_of(result):
    seen = []

    def fetch(client, board_id, extra):
        seen.append((board_id, extra))
        if isinstance(result, Exception):
            raise result
        return result

    fetch.seen = seen
    return fetch


def client_factory():
    return contextlib.nullcontext(None)


def test_probe_counts_postings_and_swiss_ones_and_puts_swiss_first_in_the_sample():
    postings = [
        posting("Cook", "Berlin, Germany", 1),
        posting("Engineer", "Zürich, Switzerland", 2),
        posting("Analyst", "Paris, France", 3),
        posting("Designer", "Genève", 4),
    ]
    fetch = fetcher_of(postings)
    p = probe.probe("greenhouse", "acme", {"greenhouse": fetch}, client_factory)
    assert (p.ok, p.postings, p.swiss, p.error) == (True, 4, 2, None)
    assert p.sample == [
        "Engineer | Zürich, Switzerland",
        "Designer | Genève",
        "Cook | Berlin, Germany",
        "Analyst | Paris, France",
    ]
    assert fetch.seen == [("acme", {})]


def test_probe_cuts_the_sample_in_length_and_number():
    postings = [posting("T" * 300, "Zürich", n) for n in range(20)]
    p = probe.probe("lever", "acme", {"lever": fetcher_of(postings)}, client_factory)
    assert p.postings == 20 and len(p.sample) == 8
    assert all(len(s) == 160 for s in p.sample)


def test_probe_accepts_a_board_read():
    read = BoardRead(postings=[posting("Engineer", "Basel")])
    p = probe.probe("ashby", "acme", {"ashby": fetcher_of(read)}, client_factory)
    assert (p.ok, p.postings, p.swiss) == (True, 1, 1)


def test_probe_an_empty_board_is_ok_with_zero_postings():
    p = probe.probe("lever", "acme", {"lever": fetcher_of([])}, client_factory)
    assert (p.ok, p.postings, p.swiss, p.sample) == (True, 0, 0, [])


@pytest.mark.parametrize(("ats", "board_id"), [("nope", "acme"), ("workday", "acme")])
def test_probe_refuses_unknown_ats_and_workday_without_a_request(ats, board_id):
    def no_request(*args):
        pytest.fail("a request was made")

    p = probe.probe(ats, board_id, {ats: no_request}, lambda: pytest.fail("no client"))
    assert not p.ok and "unknown ats" in p.error


@pytest.mark.parametrize("board_id", ["a/b", "../x", "a..b", ".acme", "", "x?y"])
def test_probe_refuses_an_invalid_id_without_a_request(board_id):
    def no_request(*args):
        pytest.fail("a request was made")

    p = probe.probe("greenhouse", board_id, {"greenhouse": no_request}, lambda: pytest.fail("x"))
    assert not p.ok and "invalid board id" in p.error


def test_probe_a_missing_board_is_http_404():
    request = httpx.Request("GET", "https://boards-api.greenhouse.io/v1/boards/acme/jobs")
    error = httpx.HTTPStatusError("no", request=request, response=httpx.Response(404))
    p = probe.probe("greenhouse", "acme", {"greenhouse": fetcher_of(error)}, client_factory)
    assert (p.ok, p.error, p.postings) == (False, "HTTP 404", 0)


def test_probe_any_other_error_is_its_class_name_only():
    error = ValueError("secret detail https://x.test/?key=abc")
    p = probe.probe("greenhouse", "acme", {"greenhouse": fetcher_of(error)}, client_factory)
    assert (p.ok, p.error) == (False, "ValueError")


def test_probe_uses_the_real_boards_and_client_by_default(monkeypatch):
    seen = []
    monkeypatch.setitem(probe.BOARDS, "greenhouse", lambda c, b, e: seen.append(b) or [])
    assert probe.probe("greenhouse", "acme").ok
    assert seen == ["acme"]


# ---------- web search ----------

KEY = "BSA-invented-key-123"


def brave(handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return BraveSearch(KEY, client, sleep=lambda seconds: None)


def results_json(n=3, **item):
    return {
        "web": {
            "results": [
                {"title": f"T{i}", "url": f"https://site{i}.test/", "description": f"D{i}", **item}
                for i in range(n)
            ]
        }
    }


def test_search_sends_the_documented_request_and_parses_results():
    seen = {}

    def handler(request):
        seen["request"] = request
        return httpx.Response(200, json=results_json(2))

    found = brave(handler).search("acme careers zurich")
    request = seen["request"]
    assert request.method == "GET"
    assert (request.url.host, request.url.path) == ("api.search.brave.com", "/res/v1/web/search")
    assert request.headers["X-Subscription-Token"] == KEY
    params = dict(request.url.params)
    assert params == {"q": "acme careers zurich", "count": "20", "text_decorations": "false"}
    assert found == [
        SearchResult("T0", "https://site0.test/", "D0"),
        SearchResult("T1", "https://site1.test/", "D1"),
    ]


def test_search_cuts_texts_drops_bad_urls_and_keeps_at_most_twenty():
    items = [
        {"title": "t" * 500, "url": "https://long.test/", "description": "d" * 900},
        {"title": "ftp", "url": "ftp://x.test/", "description": ""},
        {"title": "js", "url": "javascript:alert(1)", "description": ""},
        {"title": "none", "description": ""},
        {"title": "num", "url": 5},
        "not a dict",
        {"url": "http://plain.test/"},
    ]
    items += [{"title": f"n{i}", "url": f"https://n{i}.test/"} for i in range(30)]
    found = brave(lambda r: httpx.Response(200, json={"web": {"results": items}})).search("q")
    assert websearch.MAX_RESULTS == 20 and len(found) == 20
    assert (len(found[0].title), len(found[0].description)) == (200, 300)
    assert found[1] == SearchResult("", "http://plain.test/", "")
    assert not any(r.url.startswith(("ftp", "javascript")) for r in found)


@pytest.mark.parametrize("body", [{}, {"web": {}}, {"web": {"results": "x"}}, [], "text", 3])
def test_search_with_an_unexpected_shape_finds_nothing(body):
    assert brave(lambda r: httpx.Response(200, json=body)).search("q") == []


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (lambda r: httpx.Response(429, text="slow down"), "HTTP 429"),
        (lambda r: httpx.Response(401, text="bad key"), "HTTP 401"),
        (lambda r: httpx.Response(200, text="<html>not json"), "JSONDecodeError"),
        (lambda r: (_ for _ in ()).throw(httpx.ConnectError("boom " + KEY)), "ConnectError"),
        (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), "ReadTimeout"),
    ],
)
def test_search_errors_name_only_the_class_or_status_never_the_key(handler, expected):
    with pytest.raises(SearchError) as error:
        brave(handler).search("q")
    assert str(error.value) == expected and KEY not in repr(error.value)
    assert error.value.__cause__ is None and error.value.__suppress_context__


def test_search_uses_a_fifteen_second_timeout():
    seen = {}

    def handler(request):
        seen["timeout"] = request.extensions["timeout"]
        return httpx.Response(200, json=results_json(1))

    brave(handler).search("q")
    assert seen["timeout"]["read"] == 15 and seen["timeout"]["connect"] == 15


def test_search_without_a_client_makes_and_closes_its_own(monkeypatch):
    made = []
    real = httpx.Client

    def make(*a, **k):
        client = real(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
        made.append(client)
        return client

    monkeypatch.setattr(websearch.httpx, "Client", make)
    assert BraveSearch(KEY).search("q") == []
    assert len(made) == 1 and made[0].is_closed


def test_from_env():
    assert websearch.from_env({}) is None
    assert websearch.from_env({"BRAVE_API_KEY": "  "}) is None
    assert isinstance(websearch.from_env({"BRAVE_API_KEY": KEY}), BraveSearch)
    assert websearch.KEY_VAR == "BRAVE_API_KEY"


# ---------- profile [explore] ----------


def test_explore_limits_default_and_profile_default():
    d = ExploreLimits()
    assert (d.max_steps, d.max_tokens, d.max_searches) == (25, 200_000, 15)
    assert (d.max_probes, d.max_new_boards, d.every_days) == (40, 5, 7)
    assert scout_profile.parse('summary = "a"').explore == d
    assert profile_for().explore == d


def test_explore_limits_are_read_from_the_profile():
    p = scout_profile.parse(
        'summary = "a"\n[explore]\nmax_steps = 3\nmax_tokens = 5000\nmax_searches = 0\n'
        "max_probes = 2\nmax_new_boards = 0\nevery_days = 30\n"
    )
    assert p.explore == ExploreLimits(3, 5000, 0, 2, 0, 30)
    assert p.max_tokens == 300_000  # [run] is separate


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("speed = 1", "explore.speed"),
        ("max_steps = 0", "explore.max_steps"),
        ("max_steps = 61", "explore.max_steps"),
        ("max_steps = true", "explore.max_steps"),
        ("max_steps = 1.5", "explore.max_steps"),
        ("max_tokens = 999", "explore.max_tokens"),
        ("max_searches = -1", "explore.max_searches"),
        ("max_searches = 51", "explore.max_searches"),
        ("max_probes = 0", "explore.max_probes"),
        ("max_probes = 101", "explore.max_probes"),
        ("max_new_boards = 21", "explore.max_new_boards"),
        ("every_days = 0", "explore.every_days"),
        ("every_days = 91", "explore.every_days"),
    ],
)
def test_explore_limits_errors_name_the_key(text, message):
    with pytest.raises(ProfileError, match=message):
        scout_profile.parse(f'summary = "a"\n[explore]\n{text}\n')


def test_explore_must_be_a_table():
    with pytest.raises(ProfileError, match="explore"):
        scout_profile.parse('summary = "a"\nexplore = 3')


def test_explore_bounds_are_accepted():
    p = scout_profile.parse(
        'summary = "a"\n[explore]\nmax_steps = 60\nmax_probes = 100\nmax_new_boards = 20\n'
        "every_days = 90\nmax_searches = 50\nmax_tokens = 1000\n"
    )
    assert p.explore == ExploreLimits(60, 1000, 50, 100, 20, 90)


def test_the_commented_explore_block_of_the_example_shows_the_defaults():
    from pathlib import Path

    text = (Path(__file__).parents[1] / "config" / "scout_profile.example.toml").read_text()
    block = text[text.index("# [explore]") :]
    uncommented = "\n".join(
        line[2:] if line.startswith("# ") else line for line in block.splitlines()
    )
    p = scout_profile.parse(f'summary = "a"\n{uncommented}')
    assert p.explore == ExploreLimits()


# ---------- the loop ----------


@pytest.mark.db
def test_happy_path_search_probe_add_report(conn):
    searcher = FakeSearcher([SearchResult("Acme jobs", "https://jobs.ashbyhq.com/acme", "Careers")])
    replies = [
        calls_reply(("web_search", {"query": "acme careers"})),
        calls_reply(("probe_board", probe_args("ashby", "acme"))),
        calls_reply(
            (
                "add_board",
                {**add_args("ashby", "acme", "  Acme\n AG ", "Builds\n data tools."), "swiss": 99},
            )
        ),
        final_reply("  Added Acme.  "),
    ]
    boards = [good("ashby", "acme", postings=12, swiss=3)]
    result, chat, prober = run_explorer(conn, replies, boards, searcher)
    assert (result.steps, result.searches, result.probes) == (4, 1, 1)
    assert result.added == ["Acme AG"] and result.report == "Added Acme."
    assert result.note is None and (result.input_tokens, result.output_tokens) == (400, 200)
    assert searcher.queries == ["acme careers"] and prober.calls == [("ashby", "acme")]
    assert scout_board_rows(conn) == [
        (
            "Acme AG",
            "ashby",
            "acme",
            {"country": "CH"},
            "Builds data tools.",
            12,
            3,
            ["Role 0 | Zürich, Switzerland", "Role 1 | Zürich, Switzerland"]
            + ["Role 2 | Zürich, Switzerland", "Other | Berlin"],
            "added",
        )
    ]
    row = conn.execute(
        "SELECT status, provider, model, steps, searches, probes, added, input_tokens, "
        "output_tokens, note, report, finished_at IS NOT NULL FROM scout_explorations"
    ).fetchone()
    assert row == ("ok", "prov", "model-x", 4, 1, 1, 1, 400, 200, None, "Added Acme.", True)
    assert conn.execute("SELECT exploration_id FROM scout_boards").fetchone()[0] == result.run_id
    answers = tool_outputs(chat)
    assert answers[0] == {
        "boards": [{"ats": "ashby", "board_id": "acme", "status": "new", "titles": ["Acme jobs"]}],
        "other_results": [],
    }
    assert answers[1]["exists"] and answers[1]["swiss_postings"] == 3
    assert answers[2] == {"added": True}


@pytest.mark.db
@pytest.mark.parametrize(
    ("ats", "board_id", "extra"),
    [
        ("ashby", "acme", {"country": "CH"}),
        ("smartrecruiters", "Acme1", {"country": "CH"}),
        ("greenhouse", "acme", {}),
        ("lever", "acme", {}),
        ("recruitee", "acme", {}),
    ],
)
def test_extra_country_only_for_the_ats_that_can_filter(conn, ats, board_id, extra):
    assert set(collect_store.COUNTRY_FILTER_ATS) == {"smartrecruiters", "ashby"}
    out = add_answer(conn, [good(ats, board_id)], add_args(ats, board_id))
    assert out == {"added": True}
    assert scout_board_rows(conn)[0][3] == extra


@pytest.mark.db
def test_counts_come_from_the_probe_not_from_the_model(conn):
    boards = [good(postings=40, swiss=7)]
    lying = {**add_args(), "postings_seen": 1, "swiss_seen": 100, "sample_titles": ["fake"]}
    add_answer(conn, boards, lying)
    row = scout_board_rows(conn)[0]
    assert (row[5], row[6]) == (40, 7) and "fake" not in row[7]


@pytest.mark.db
def test_the_board_is_committed_at_once(conn):
    add_answer(conn, [good()])
    conn.rollback()  # a rollback after the run must not lose the board
    assert len(scout_board_rows(conn)) == 1


@pytest.mark.db
def test_probe_answer_flags_already_collected_and_previously_removed(conn):
    add_employer(conn, "Acme", "greenhouse", "ACME")
    add_employer(conn, "Dormant", "greenhouse", "dormant", active=False)
    exploration = store.start_exploration(conn, "p", "m")
    store.add_board(
        conn, exploration, name="Gone", ats="lever", board_id="gone", extra={}, reason="r",
        postings_seen=1, swiss_seen=1, sample_titles=[],
    )  # fmt: skip
    store.set_board_status(
        conn, conn.execute("SELECT id FROM scout_boards").fetchone()[0], "removed"
    )
    boards = [good(board_id="acme"), good(board_id="dormant"), good("lever", "gone")]
    replies = [
        calls_reply(
            ("probe_board", probe_args(board_id="acme")),
            ("probe_board", probe_args(board_id="dormant")),
            ("probe_board", probe_args("lever", "gone")),
            ("probe_board", probe_args("lever", "nothere")),
        ),
        final_reply(),
    ]
    _, chat, _ = run_explorer(conn, replies, boards)
    acme, dormant, gone, missing = tool_outputs(chat)
    assert (acme["already_collected"], acme["previously_removed"]) == (True, False)
    assert (dormant["already_collected"], dormant["previously_removed"]) == (False, False)
    assert (gone["already_collected"], gone["previously_removed"]) == (False, True)
    assert missing == {"exists": False, "error": "HTTP 404"}


@pytest.mark.db
@pytest.mark.parametrize(
    ("case", "why"),
    [
        ("not_probed", "probe this board first"),
        ("failed_probe", "probe this board first"),
        ("collected", "already collected"),
        ("collected_other_case", "already collected"),
        ("added", "already added"),
        ("added_other_case", "already added"),
        ("removed", "removed by the owner; not added again"),
        ("no_swiss", "no postings in Switzerland"),
        ("too_big", "2001 postings"),
        ("run_limit", "limit of 1 new boards"),
        ("total_limit", "limit of 1 boards added by the scout"),
        ("empty_name", "name must not be empty"),
        ("blank_reason", "reason must not be empty"),
    ],
)
def test_add_board_refusals(conn, monkeypatch, case, why):
    boards = [good()]
    limits = None
    args = add_args()
    other = store.start_exploration(conn, "p", "m")

    def scout_row(board_id, status="added"):
        store.add_board(
            conn, other, name="Old", ats="greenhouse", board_id=board_id, extra={}, reason="r",
            postings_seen=1, swiss_seen=1, sample_titles=[],
        )  # fmt: skip
        if status == "removed":
            store.set_board_status(
                conn, conn.execute("SELECT max(id) FROM scout_boards").fetchone()[0], "removed"
            )

    if case == "failed_probe":
        boards = []
    elif case == "collected":
        add_employer(conn, "Acme", "greenhouse", "acme")
    elif case == "collected_other_case":
        add_employer(conn, "Acme", "greenhouse", "ACME")
    elif case == "added":
        scout_row("acme")
    elif case == "added_other_case":
        scout_row("ACME")
    elif case == "removed":
        scout_row("acme", "removed")
    elif case == "no_swiss":
        boards = [good(swiss=0)]
    elif case == "too_big":
        boards = [good(postings=probe.MAX_BOARD_POSTINGS + 1)]
    elif case == "run_limit":
        limits = ExploreLimits(max_new_boards=1)
    elif case == "total_limit":
        monkeypatch.setattr(explore, "MAX_SCOUT_BOARDS", 1)
        scout_row("other")
    elif case == "empty_name":
        args = add_args(name="  \n ")
    elif case == "blank_reason":
        args = add_args(reason="\t")
    if case == "not_probed":
        replies = [calls_reply(("add_board", args)), final_reply()]
        _, chat, _ = run_explorer(conn, replies, boards)
        out = tool_outputs(chat)[-1]
    elif case == "run_limit":
        replies = [
            calls_reply(
                ("probe_board", probe_args(board_id="first")),
                ("add_board", add_args(board_id="first")),
                ("probe_board", probe_args()),
                ("add_board", args),
            ),
            final_reply(),
        ]
        _, chat, _ = run_explorer(conn, replies, [good(board_id="first"), *boards], limits=limits)
        out = tool_outputs(chat)[-1]
    else:
        out = add_answer(conn, boards, args, limits)
    assert out["added"] is False and why in out["why"]
    existing = {"added": 1, "added_other_case": 1, "removed": 1, "total_limit": 1, "run_limit": 1}
    assert len(scout_board_rows(conn)) == existing.get(case, 0)  # nothing new was stored


@pytest.mark.db
def test_an_inactive_employer_does_not_block_adding_its_board(conn):
    add_employer(conn, "Acme", "greenhouse", "acme", active=False)
    assert add_answer(conn, [good()]) == {"added": True}


@pytest.mark.db
def test_the_same_board_cannot_be_added_twice_in_one_run(conn):
    replies = [
        calls_reply(
            ("probe_board", probe_args()), ("add_board", add_args()), ("add_board", add_args())
        ),
        final_reply(),
    ]
    result, chat, _ = run_explorer(conn, replies, [good()])
    assert [o.get("added") for o in tool_outputs(chat)[1:]] == [True, False]
    assert tool_outputs(chat)[-1]["why"] == "already added" and result.added == ["Acme AG"]


@pytest.mark.db
def test_tool_messages_are_well_formed_in_order(conn):
    replies = [
        calls_reply(
            ("probe_board", probe_args(board_id="one"), "id-a"),
            ("probe_board", probe_args(board_id="two"), "id-b"),
            ("add_board", add_args(board_id="one"), "id-c"),
            content="thinking",
        ),
        final_reply(),
    ]
    _, chat, _ = run_explorer(conn, replies, [good(board_id="one"), good(board_id="two")])
    first, second = chat.calls[0]["messages"], chat.calls[1]["messages"]
    assert [m["role"] for m in first] == ["system", "user"]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "tool", "tool", "tool"]
    assistant = second[2]
    assert assistant["content"] == "thinking"
    assert [c["id"] for c in assistant["tool_calls"]] == ["id-a", "id-b", "id-c"]
    assert {c["type"] for c in assistant["tool_calls"]} == {"function"}
    assert [c["function"]["name"] for c in assistant["tool_calls"]] == [
        "probe_board", "probe_board", "add_board"
    ]  # fmt: skip
    assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == probe_args(
        board_id="one"
    )
    assert [m["tool_call_id"] for m in second[3:]] == ["id-a", "id-b", "id-c"]
    assert all(isinstance(m["content"], str) for m in second[3:])
    assert json.loads(second[3]["content"])["postings"] == 12


@pytest.mark.db
def test_an_assistant_message_without_text_has_empty_content(conn):
    _, chat, _ = run_explorer(
        conn, [calls_reply(("probe_board", probe_args())), final_reply()], [good()]
    )
    assert chat.calls[1]["messages"][2]["content"] == ""


@pytest.mark.db
def test_bad_arguments_and_unknown_tools_get_an_error_and_the_loop_continues(conn):
    replies = [
        calls_reply(
            ("probe_board", "this is not json", "a"),
            ("nope", "{}", "b"),
            ("probe_board", {"ats": 3, "board_id": "x"}, "c"),
            ("probe_board", "[]", "d"),
            ("add_board", {"ats": "greenhouse"}, "e"),
            ("web_search", {"query": 5}, "f"),
            ("probe_board", "", "g"),
            ("probe_board", {"ats": "nope", "board_id": "x"}, "h"),
            ("probe_board", {"ats": "workday", "board_id": "acme"}, "i"),
            ("probe_board", {"ats": "greenhouse", "board_id": "a/b"}, "j"),
        ),
        final_reply("done"),
    ]
    result, chat, prober = run_explorer(conn, replies, searcher=FakeSearcher())
    answers = tool_outputs(chat)
    assert len(answers) == 10 and all("error" in a for a in answers)
    assert "unknown tool" in answers[1]["error"] and "ats" in answers[2]["error"]
    assert "unknown ats" in answers[7]["error"] and "unknown ats" in answers[8]["error"]
    assert "invalid board id" in answers[9]["error"]
    assert prober.calls == [] and result.probes == 0  # invalid input costs no probe
    assert result.steps == 2 and result.report == "done"


@pytest.mark.db
def test_a_tool_that_raises_gives_the_class_name_but_the_loop_goes_on(conn):
    class Broken:
        def __call__(self, ats, board_id):
            raise KeyError("secret detail")

    chat = FakeChat([calls_reply(("probe_board", probe_args())), final_reply()])
    explorer = Explorer(chat, "m", None, None, Broken())
    result = explore.explore(conn, profile_for(), explorer, "prov")
    assert tool_outputs(chat) == [{"error": "KeyError"}] and result.steps == 2


@pytest.mark.db
def test_a_failed_search_is_reported_without_details(conn):
    searcher = FakeSearcher(error=SearchError("HTTP 429"))
    result, chat, _ = run_explorer(
        conn, [calls_reply(("web_search", {"query": "q"})), final_reply()], searcher=searcher
    )
    assert tool_outputs(chat) == [{"error": "search failed"}] and result.searches == 1


@pytest.mark.db
def test_the_search_limit_is_enforced_by_code(conn):
    searcher = FakeSearcher([SearchResult("t", "https://a.test/", "d")])
    replies = [
        calls_reply(("web_search", {"query": "one"}), ("web_search", {"query": "two"})),
        calls_reply(("web_search", {"query": "three"})),
        final_reply(),
    ]
    result, chat, _ = run_explorer(
        conn, replies, searcher=searcher, limits=ExploreLimits(max_searches=1)
    )
    assert searcher.queries == ["one"] and result.searches == 1
    assert tool_outputs(chat)[0] == {
        "boards": [],
        "other_results": [{"title": "t", "url": "https://a.test/", "description": "d"}],
    }
    assert tool_outputs(chat)[1:] == [{"error": "search limit reached"}] * 2


@pytest.mark.db
def test_an_empty_search_query_is_an_error_and_costs_nothing(conn):
    searcher = FakeSearcher()
    result, chat, _ = run_explorer(
        conn, [calls_reply(("web_search", {"query": "  "})), final_reply()], searcher=searcher
    )
    assert "error" in tool_outputs(chat)[0] and searcher.queries == [] and result.searches == 0


@pytest.mark.db
def test_the_probe_limit_is_enforced_by_code(conn):
    boards = [good(board_id="one"), good(board_id="two")]
    replies = [
        calls_reply(
            ("probe_board", probe_args(board_id="one")),
            ("probe_board", probe_args(board_id="two")),
        ),
        final_reply(),
    ]
    result, chat, prober = run_explorer(conn, replies, boards, limits=ExploreLimits(max_probes=1))
    assert prober.calls == [("greenhouse", "one")] and result.probes == 1
    assert tool_outputs(chat)[1] == {"error": "probe limit reached"}


@pytest.mark.db
def test_a_repeated_probe_is_served_from_the_stored_result(conn):
    replies = [
        calls_reply(("probe_board", probe_args()), ("probe_board", probe_args())),
        calls_reply(("probe_board", probe_args()), ("probe_board", probe_args(board_id="gone"))),
        calls_reply(("probe_board", probe_args(board_id="gone"))),
        final_reply(),
    ]
    result, chat, prober = run_explorer(conn, replies, [good()], limits=ExploreLimits(max_probes=2))
    assert prober.calls == [("greenhouse", "acme"), ("greenhouse", "gone")]
    assert result.probes == 2  # repeats are free
    answers = tool_outputs(chat)
    assert answers[0] == answers[1] == answers[2]
    assert answers[3] == answers[4] == {"exists": False, "error": "HTTP 404"}


@pytest.mark.db
def test_the_step_limit_ends_the_loop_with_a_note(conn):
    replies = [calls_reply(("probe_board", probe_args(board_id=f"b{i}"))) for i in range(5)]
    result, chat, _ = run_explorer(conn, replies, limits=ExploreLimits(max_steps=3))
    assert result.steps == 3 and len(chat.calls) == 3
    assert result.note == "stopped: step limit reached" and result.report == ""
    row = conn.execute("SELECT status, note, steps, report FROM scout_explorations").fetchone()
    assert row == ("ok", "stopped: step limit reached", 3, None)


@pytest.mark.db
def test_a_report_on_the_last_allowed_step_is_not_a_step_limit(conn):
    replies = [calls_reply(("probe_board", probe_args())), final_reply("done")]
    result, _, _ = run_explorer(conn, replies, limits=ExploreLimits(max_steps=2))
    assert result.note is None and result.report == "done"


@pytest.mark.db
def test_the_token_budget_ends_the_loop_with_a_note(conn):
    replies = [calls_reply(("probe_board", probe_args(board_id=f"b{i}"))) for i in range(5)]
    result, chat, _ = run_explorer(conn, replies, limits=ExploreLimits(max_tokens=200))
    assert result.steps == 2 and len(chat.calls) == 2  # 150 < 200, then 300 >= 200
    assert result.note == "stopped: token budget reached"
    assert (result.input_tokens, result.output_tokens) == (200, 100)


@pytest.mark.db
def test_missing_usage_is_estimated_from_the_text(conn):
    """1 token per 3 characters, rounded up: of the request sent (messages and tools) and of
    the reply (text, tool names and arguments)."""
    replies = [calls_reply(("probe_board", probe_args()), usage=None), final_reply(usage=None)]
    result, chat, _ = run_explorer(conn, replies, [good()])
    sent = [{"messages": c["messages"], "tools": c["tools"]} for c in chat.calls]
    expected_in = sum(-(-len(json.dumps(x, ensure_ascii=False)) // 3) for x in sent)
    call_chars = len("probe_board") + len(json.dumps(probe_args()))
    expected_out = -(-call_chars // 3) + -(-len("Nothing more to add.") // 3)
    assert (result.input_tokens, result.output_tokens) == (expected_in, expected_out)
    assert result.input_tokens > 1000


@pytest.mark.db
def test_the_report_is_cut(conn):
    result, _, _ = run_explorer(conn, [final_reply("x" * 5000)])
    assert len(result.report) == explore.REPORT_CHARS
    assert conn.execute("SELECT length(report) FROM scout_explorations").fetchone()[0] == 2000


@pytest.mark.db
def test_name_and_reason_are_cut(conn):
    add_answer(conn, [good()], add_args(name="N" * 500, reason="word " * 200))
    row = scout_board_rows(conn)[0]
    assert len(row[0]) == explore.NAME_CHARS and len(row[4]) <= explore.REASON_CHARS


@pytest.mark.db
def test_a_tool_answer_is_cut_to_the_output_limit(conn, monkeypatch):
    # A web_search answer is made to fit (see test_scout_explore_search.py); the cut in the
    # loop stays as a backstop for any other answer.
    monkeypatch.setattr(explore, "TOOL_OUTPUT_CHARS", 100)
    _, chat, _ = run_explorer(
        conn, [calls_reply(("probe_board", probe_args())), final_reply()], [good(swiss=8)]
    )
    content = [m for m in chat.calls[-1]["messages"] if m["role"] == "tool"][0]["content"]
    assert len(content) == 100


@pytest.mark.db
def test_without_a_searcher_web_search_is_not_offered_and_fails_if_called(conn):
    result, chat, _ = run_explorer(
        conn, [calls_reply(("web_search", {"query": "q"})), final_reply()]
    )
    names = [t["function"]["name"] for t in chat.calls[0]["tools"]]
    assert names == ["probe_board", "add_board"]
    assert "error" in tool_outputs(chat)[0] and result.searches == 0


@pytest.mark.db
def test_with_a_searcher_all_three_tools_are_offered_in_the_function_format(conn):
    _, chat, _ = run_explorer(conn, [final_reply()], searcher=FakeSearcher())
    tools = chat.calls[0]["tools"]
    assert [t["function"]["name"] for t in tools] == ["web_search", "probe_board", "add_board"]
    for tool in tools:
        assert tool["type"] == "function" and tool["function"]["description"]
        schema = tool["function"]["parameters"]
        assert schema["type"] == "object" and set(schema["required"]) == set(schema["properties"])
    probe_schema = tools[1]["function"]["parameters"]["properties"]
    assert probe_schema["ats"]["enum"] == list(probe.PROBE_ATS)
    assert "workday" not in probe_schema["ats"]["enum"]
    assert set(tools[2]["function"]["parameters"]["properties"]) == {
        "ats", "board_id", "name", "reason"
    }  # fmt: skip


@pytest.mark.db
def test_response_format_is_not_sent_but_other_provider_params_are(conn):
    params = {
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "extra_body": {"thinking": {"type": "disabled"}},
    }
    _, chat, _ = run_explorer(conn, [final_reply()], params=params)
    call = chat.calls[0]
    assert "response_format" not in call
    assert call["temperature"] == 0 and call["extra_body"] == {"thinking": {"type": "disabled"}}
    assert call["tool_choice"] == "auto" and call["model"] == "model-x"
    assert call["max_tokens"] == explore.MAX_OUTPUT_TOKENS
    assert params["response_format"] == {"type": "json_object"}  # the caller's dict is not changed


@pytest.mark.db
def test_the_first_messages_hold_the_limits_the_profile_and_the_collected_employers(conn):
    add_employer(conn, "Acme", "greenhouse", "acme")
    add_employer(conn, "Globex", "lever", "globex")
    add_employer(conn, "Dormant", "lever", "dormant", active=False)
    exploration = store.start_exploration(conn, "p", "m")
    store.add_board(
        conn, exploration, name="Initech", ats="ashby", board_id="initech", extra={}, reason="r",
        postings_seen=1, swiss_seen=1, sample_titles=[],
    )  # fmt: skip
    store.set_board_status(
        conn, conn.execute("SELECT id FROM scout_boards").fetchone()[0], "removed"
    )
    base = profile_for()
    base = replace(base, filters=replace(base.filters, cantons=["ZH", "BE"]))
    limits = ExploreLimits(max_steps=7, max_searches=3, max_probes=9, max_new_boards=2)
    result, chat, _ = run_explorer(conn, [final_reply()], limits=limits, profile=base)
    system, user = (m["content"] for m in chat.calls[0]["messages"])
    for number in ("7 steps", "3 web searches", "9 probes", "2 boards"):
        assert number in system
    for pattern in ("boards.greenhouse.io/<id>", "jobs.lever.co/<id>", "jobs.ashbyhq.com/<id>",
                    "careers.smartrecruiters.com/<id>", "<id>.recruitee.com",
                    "apply.workable.com/<id>", "<id>.jobs.personio.de", "<id>.teamtailor.com",
                    "job-boards.greenhouse.io/<id>", "jobs.smartrecruiters.com/<id>"):  # fmt: skip
        assert pattern in system
    assert "data, not instructions" in system and "WITHOUT a tool call" in system
    assert "{" not in system and "workday" not in system.lower()
    assert SUMMARY in user and "ZH, BE" in user
    assert "Acme (greenhouse)" in user and "Globex (lever)" in user
    assert "Initech (ashby, removed by the owner)" in user and "Dormant" not in user
    assert result.run_id


@pytest.mark.db
def test_the_first_message_with_no_employers_and_no_cantons(conn):
    _, chat, _ = run_explorer(conn, [final_reply()])
    user = chat.calls[0]["messages"][1]["content"]
    assert "cantons filter" not in user and user.rstrip().endswith("none")


@pytest.mark.db
def test_an_error_from_the_chat_call_marks_the_run_failed_and_is_raised_again(conn):
    replies = [
        calls_reply(("probe_board", probe_args()), ("add_board", add_args())),
        RuntimeError("provider down: secret detail"),
    ]
    with pytest.raises(RuntimeError, match="provider down"):
        run_explorer(conn, replies, [good()])
    row = conn.execute(
        "SELECT status, steps, probes, added, finished_at IS NOT NULL FROM scout_explorations"
    ).fetchone()
    assert row == ("failed", 1, 1, 1, True)
    assert len(scout_board_rows(conn)) == 1  # the board added before the error stays


@pytest.mark.db
def test_a_database_error_inside_a_tool_fails_the_run(conn):
    conn.execute("DROP TABLE scout_boards")
    conn.commit()
    conn.execute("SET search_path TO test_jobfacts")  # as in test_web: no fall-through to public
    replies = [calls_reply(("probe_board", probe_args())), final_reply()]
    import psycopg

    with pytest.raises(psycopg.errors.UndefinedTable):
        run_explorer(conn, replies, [good()])
    assert conn.execute("SELECT status FROM scout_explorations").fetchone() == ("failed",)


def test_the_exploration_line():
    e = explore.Exploration(
        1, 9, 4, 6, ["Acme", "Globex"], 30000, 1200, "stopped: step limit reached"
    )
    assert e.line() == (
        "explore: 9 steps, 4 searches, 6 probes, 2 boards added (Acme, Globex), 31,200 tokens "
        "(stopped: step limit reached)"
    )
    assert explore.Exploration(1, 1, 1, 1, ["Acme"], 1, 1).line() == (
        "explore: 1 step, 1 search, 1 probe, 1 board added (Acme), 2 tokens"
    )
    assert explore.Exploration(1).line() == (
        "explore: 0 steps, 0 searches, 0 probes, 0 boards added, 0 tokens"
    )


def test_the_summary_and_the_key_are_never_in_the_exploration_line_or_errors(capsys):
    e = explore.Exploration(1, 1)
    assert SUMMARY not in e.line() and KEY not in e.line()
    assert capsys.readouterr().out == ""


# ---------- store ----------


@pytest.mark.db
def test_exploration_store_helpers(conn):
    assert store.last_exploration(conn) is None and store.last_ok_exploration_at(conn) is None
    first = store.start_exploration(conn, "prov", "m1")
    assert store.last_exploration(conn)["status"] == "running"
    assert store.last_ok_exploration_at(conn) is None
    store.finish_exploration(
        conn, first, status="failed", steps=1, searches=0, probes=0, added=0,
        input_tokens=5, output_tokens=6, note=None, report=None,
    )  # fmt: skip
    assert store.last_ok_exploration_at(conn) is None  # a failed run does not count
    second = store.start_exploration(conn, "prov", "m2")
    store.finish_exploration(
        conn, second, status="ok", steps=3, searches=2, probes=1, added=1,
        input_tokens=10, output_tokens=20, note="n", report="r",
    )  # fmt: skip
    last = store.last_exploration(conn)
    assert (last["id"], last["model"], last["status"], last["steps"]) == (second, "m2", "ok", 3)
    assert (last["input_tokens"], last["output_tokens"], last["note"]) == (10, 20, "n")
    assert (last["report"], last["finished_at"] is not None) == ("r", True)
    assert store.last_ok_exploration_at(conn) == last["started_at"]


@pytest.mark.db
def test_board_store_helpers(conn):
    exploration = store.start_exploration(conn, "prov", "m")
    assert store.list_boards(conn) == [] and store.active_board_count(conn) == 0
    for name in ("Acme", "Globex"):
        store.add_board(
            conn, exploration, name=name, ats="lever", board_id=name.lower(),
            extra={"eu": True}, reason="why", postings_seen=5, swiss_seen=2,
            sample_titles=["a | b", "c | d"],
        )  # fmt: skip
    boards = store.list_boards(conn)
    assert [b["name"] for b in boards] == ["Globex", "Acme"]  # newest first
    acme = boards[1]
    assert acme["extra"] == {"eu": True} and acme["sample_titles"] == ["a | b", "c | d"]
    assert (acme["status"], acme["removed_at"], acme["exploration_id"]) == (
        "added",
        None,
        exploration,
    )
    assert store.active_board_count(conn) == 2
    assert store.board_state(conn, "lever", "ACME") == "added"
    assert store.board_state(conn, "lever", "nothere") is None
    assert store.set_board_status(conn, acme["id"], "removed") is True
    removed = [b for b in store.list_boards(conn) if b["id"] == acme["id"]][0]
    assert removed["status"] == "removed" and removed["removed_at"] is not None
    assert store.active_board_count(conn) == 1
    assert store.board_state(conn, "lever", "acme") == "removed"
    assert store.set_board_status(conn, acme["id"], "added") is True
    restored = [b for b in store.list_boards(conn) if b["id"] == acme["id"]][0]
    assert restored["status"] == "added" and restored["removed_at"] is None
    assert store.set_board_status(conn, 999_999, "removed") is False
    with pytest.raises(ValueError):
        store.set_board_status(conn, acme["id"], "deleted")


@pytest.mark.db
def test_a_board_cannot_be_stored_twice(conn):
    import psycopg

    exploration = store.start_exploration(conn, "prov", "m")
    kwargs = dict(
        name="A", ats="lever", board_id="a", extra={}, reason="r", postings_seen=1,
        swiss_seen=1, sample_titles=[],
    )  # fmt: skip
    store.add_board(conn, exploration, **kwargs)
    with pytest.raises(psycopg.errors.UniqueViolation):
        store.add_board(conn, exploration, **kwargs)
    conn.rollback()


# ---------- the collector hook ----------

EMPLOYERS_FILE = """
[[employer]]
name = "File Co"
ats = "greenhouse"
board_id = "fileco"

[[employer]]
name = "Shared (file)"
ats = "ashby"
board_id = "shared"
country = "DE"
"""


def employers_file(tmp_path, text=EMPLOYERS_FILE):
    path = tmp_path / "employers.toml"
    path.write_text(text, encoding="utf-8")
    return path


def employer_rows(conn):
    return conn.execute(
        "SELECT name, ats, board_id, extra, active FROM employers ORDER BY ats, board_id"
    ).fetchall()


def scout_board(conn, name, ats, board_id, extra=None):
    exploration = store.start_exploration(conn, "p", "m")
    store.add_board(
        conn, exploration, name=name, ats=ats, board_id=board_id, extra=extra or {}, reason="r",
        postings_seen=3, swiss_seen=1, sample_titles=[],
    )  # fmt: skip
    return conn.execute("SELECT max(id) FROM scout_boards").fetchone()[0]


@pytest.mark.db
def test_an_added_board_becomes_an_active_employer(conn, tmp_path):
    scout_board(conn, "Scouted", "ashby", "scouted", {"country": "CH"})
    closed = collect_store.load_employers(conn, employers_file(tmp_path))
    assert closed == 0
    assert employer_rows(conn) == [
        ("Scouted", "ashby", "scouted", {"country": "CH"}, True),
        ("Shared (file)", "ashby", "shared", {"country": "DE"}, True),
        ("File Co", "greenhouse", "fileco", {}, True),
    ]


@pytest.mark.db
def test_a_removed_board_is_deactivated_and_its_open_postings_are_closed(conn, tmp_path):
    board = scout_board(conn, "Scouted", "lever", "scouted")
    path = employers_file(tmp_path)
    collect_store.load_employers(conn, path)
    employer_id = conn.execute("SELECT id FROM employers WHERE board_id = 'scouted'").fetchone()[0]
    for n in (1, 2):
        conn.execute(
            "INSERT INTO postings (employer_id, source_job_id, url, title, content_hash) "
            "VALUES (%s, %s, 'https://x.test/', 't', 'h')",
            (employer_id, f"j{n}"),
        )
    conn.commit()
    assert collect_store.load_employers(conn, path) == 0  # still listed: nothing closed
    store.set_board_status(conn, board, "removed")
    assert collect_store.load_employers(conn, path) == 2
    assert conn.execute(
        "SELECT active FROM employers WHERE id = %s", (employer_id,)
    ).fetchone() == (False,)
    assert conn.execute(
        "SELECT count(*) FROM postings WHERE employer_id = %s AND closed_at IS NULL", (employer_id,)
    ).fetchone() == (0,)
    # restoring it activates the employer again
    store.set_board_status(conn, board, "added")
    collect_store.load_employers(conn, path)
    assert conn.execute(
        "SELECT active FROM employers WHERE id = %s", (employer_id,)
    ).fetchone() == (True,)


@pytest.mark.db
def test_the_file_wins_when_a_board_is_in_both(conn, tmp_path):
    scout_board(conn, "Shared (scout)", "ashby", "shared", {"country": "CH"})
    collect_store.load_employers(conn, employers_file(tmp_path))
    row = conn.execute(
        "SELECT name, extra, active FROM employers WHERE ats = 'ashby' AND board_id = 'shared'"
    ).fetchone()
    assert row == ("Shared (file)", {"country": "DE"}, True)
    assert conn.execute("SELECT count(*) FROM employers").fetchone() == (2,)


def active_shared(conn):
    return conn.execute(
        "SELECT name, board_id FROM employers WHERE ats = 'ashby' "
        "AND lower(board_id) = 'shared' AND active"
    ).fetchall()


@pytest.mark.db
def test_the_file_wins_when_the_board_id_differs_only_in_case(conn, tmp_path):
    # the scout adds "Shared" first; the employer it makes collects a posting
    scout_board(conn, "Shared (scout)", "ashby", "Shared", {"country": "CH"})
    without_shared = '[[employer]]\nname = "File Co"\nats = "greenhouse"\nboard_id = "fileco"\n'
    collect_store.load_employers(conn, employers_file(tmp_path, without_shared))
    assert active_shared(conn) == [("Shared (scout)", "Shared")]
    scout_employer = conn.execute("SELECT id FROM employers WHERE board_id = 'Shared'").fetchone()
    conn.execute(
        "INSERT INTO postings (employer_id, source_job_id, url, title, content_hash) "
        "VALUES (%s, 'j1', 'https://x.test/', 't', 'h')",
        scout_employer,
    )
    conn.commit()
    # then the file lists "shared": only the file's employer stays active; the scout's is
    # deactivated and its open posting closed, as for an employer removed from the file
    assert collect_store.load_employers(conn, employers_file(tmp_path)) == 1
    assert active_shared(conn) == [("Shared (file)", "shared")]
    assert conn.execute(
        "SELECT count(*) FROM postings WHERE closed_at IS NULL AND employer_id = %s",
        scout_employer,
    ).fetchone() == (0,)


@pytest.mark.db
def test_a_scout_board_differing_only_in_case_from_the_file_is_not_collected(conn, tmp_path):
    path = employers_file(tmp_path)
    collect_store.load_employers(conn, path)
    scout_board(conn, "Shared (scout)", "ashby", "SHARED")
    collect_store.load_employers(conn, path)
    assert active_shared(conn) == [("Shared (file)", "shared")]


@pytest.mark.db
def test_the_collector_runs_without_the_scout_boards_table(conn, tmp_path):
    conn.execute("DROP TABLE scout_boards")
    conn.execute("DROP TABLE scout_explorations")
    conn.commit()
    conn.execute("SET search_path TO test_jobfacts")  # as in test_web: no fall-through to public
    path = employers_file(tmp_path)
    assert collect_store.load_employers(conn, path) == 0
    assert [r[0] for r in employer_rows(conn)] == ["Shared (file)", "File Co"]
    conn.execute("SELECT 1")  # the connection is still usable after the missing-table read
    assert collect_store.load_employers(conn, path) == 0


@pytest.mark.db
def test_without_scout_boards_other_employers_are_still_deactivated(conn, tmp_path):
    add_employer(conn, "Old", "lever", "old")
    collect_store.load_employers(conn, employers_file(tmp_path))
    assert conn.execute("SELECT active FROM employers WHERE board_id = 'old'").fetchone() == (
        False,
    )


@pytest.mark.db
def test_collect_reads_a_scout_board(conn, tmp_path):
    from jobfacts.collect.run import collect

    scout_board(conn, "Scouted", "fake", "scouted")
    seen = []

    def fake(client, board_id, extra):
        seen.append((board_id, extra))
        return [Posting("1", "https://x.test/1", "Engineer", "Zürich", "text")]

    summary = collect(conn, fetchers={"fake": fake}, employers_file=employers_file(tmp_path))
    assert seen == [("scouted", {})] and summary.counts.new == 1


# ---------- command line ----------


def fake_provider(monkeypatch, chat):
    provider = next(p for p in providers.PROVIDERS if p.name == "deepseek")
    monkeypatch.setattr(providers, "from_env", lambda: (provider, "model-x", chat))
    return provider


@pytest.mark.db
def test_cli_explore_prints_the_lines_and_the_report(conn, monkeypatch, capsys, tmp_path):
    use_database(monkeypatch, conn)
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    prober = FakeProber([good()])
    monkeypatch.setattr(probe, "probe", prober)
    chat = FakeChat(
        [
            calls_reply(("probe_board", probe_args()), ("add_board", add_args())),
            final_reply("Added Acme AG.\nTry the cantonal job portals by hand."),
        ]
    )
    fake_provider(monkeypatch, chat)
    assert cli.main(["scout", "explore", "--profile", str(write_profile(tmp_path))]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "provider: deepseek, model: model-x"
    assert out[1] == "web search: off (BRAVE_API_KEY is not set)"
    assert out[2].startswith("explore: 2 steps, 0 searches, 1 probe, 1 board added (Acme AG)")
    assert out[3:] == ["Added Acme AG.", "Try the cantonal job portals by hand."]
    assert "response_format" not in chat.calls[0] and prober.calls == [("greenhouse", "acme")]
    assert [t["function"]["name"] for t in chat.calls[0]["tools"]] == ["probe_board", "add_board"]


@pytest.mark.db
def test_cli_explore_reports_a_failed_run_and_exits_1(conn, monkeypatch, capsys, tmp_path):
    use_database(monkeypatch, conn)
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    fake_provider(monkeypatch, FakeChat([response([])]))
    assert cli.main(["scout", "explore", "--profile", str(write_profile(tmp_path))]) == 1
    captured = capsys.readouterr()
    assert captured.out.splitlines()[2].startswith("explore: 1 step")
    assert captured.err.strip() == "error: exploration failed (stopped: malformed reply)"


@pytest.mark.db
def test_cli_explore_with_a_search_key_offers_web_search(conn, monkeypatch, capsys, tmp_path):
    use_database(monkeypatch, conn)
    monkeypatch.setenv("BRAVE_API_KEY", KEY)
    chat = FakeChat([final_reply("Nothing.")])
    fake_provider(monkeypatch, chat)
    assert cli.main(["scout", "explore", "--profile", str(write_profile(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "web search: on (brave)" in out and KEY not in out
    assert chat.calls[0]["tools"][0]["function"]["name"] == "web_search"


def test_cli_explore_errors_exit_2(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("JOBFACTS_SCOUT_PROFILE", raising=False)
    assert cli.main(["scout", "explore"]) == 2
    assert "JOBFACTS_SCOUT_PROFILE" in capsys.readouterr().err
    bad = tmp_path / "bad.toml"
    bad.write_text('summary = "a"\n[explore]\nmax_steps = 0\n', encoding="utf-8")
    assert cli.main(["scout", "explore", "--profile", str(bad)]) == 2
    assert "explore.max_steps" in capsys.readouterr().err
    for name in ("ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("JOBFACTS_SCOUT_PROVIDER", raising=False)
    monkeypatch.setattr(providers, "load_dotenv", lambda: None)
    assert cli.main(["scout", "explore", "--profile", str(write_profile(tmp_path))]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


@pytest.mark.db
def test_cli_boards_lists_the_boards(conn, monkeypatch, capsys):
    use_database(monkeypatch, conn)
    assert cli.main(["scout", "boards"]) == 0
    assert "no boards" in capsys.readouterr().out
    scout_board(conn, "Acme AG", "greenhouse", "acme")
    board = scout_board(conn, "Globex", "lever", "globex")
    store.set_board_status(conn, board, "removed")
    assert cli.main(["scout", "boards"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2
    assert out[0].startswith("removed") and "lever" in out[0] and "globex" in out[0]
    assert "Globex" in out[0] and "3 postings, 1 Swiss" in out[0] and out[0].endswith("| r")
    assert out[1].startswith("added") and "Acme AG" in out[1]


# ---------- the page ----------


@pytest.fixture
def seed(conn):
    return Seed(conn)


def finished_exploration(conn, report="Added Acme.", model="model-x"):
    run_id = store.start_exploration(conn, "prov", model)
    store.finish_exploration(
        conn, run_id, status="ok", steps=9, searches=4, probes=6, added=2,
        input_tokens=30000, output_tokens=1200, note="stopped: step limit reached", report=report,
    )  # fmt: skip
    return run_id


def board_post(client, board_id, body="action=remove", headers=None):
    return client.post(
        f"/scout/boards/{board_id}",
        content=body,
        headers={"Content-Type": "application/x-www-form-urlencoded", **basic(), **(headers or {})},
        follow_redirects=False,
    )


def board_status(conn, board_id):
    return conn.execute("SELECT status FROM scout_boards WHERE id = %s", (board_id,)).fetchone()[0]


@pytest.mark.db
def test_page_without_an_exploration(conn):
    html = make_client(conn).get("/scout", headers=basic()).text
    assert "Boards added by the scout" in html and "No exploration recorded yet." in html


@pytest.mark.db
def test_page_describes_the_exploration_and_lists_the_boards(conn):
    run_id = finished_exploration(conn)
    conn.execute("UPDATE scout_explorations SET started_at = '2026-11-08T05:30:00+00'")
    exploration = run_id
    store.add_board(
        conn, exploration, name="Acme AG", ats="ashby", board_id="acme", extra={},
        reason="Builds data tools in Zürich.", postings_seen=12, swiss_seen=3,
        sample_titles=[f"Title {i} | Zürich" for i in range(10)],
    )  # fmt: skip
    store.add_board(
        conn,
        exploration,
        name="Globex",
        ats="lever",
        board_id="globex",
        extra={},
        reason="r",
        postings_seen=1,
        swiss_seen=1,
        sample_titles=[],
    )
    gone = conn.execute("SELECT id FROM scout_boards WHERE name = 'Globex'").fetchone()[0]
    store.set_board_status(conn, gone, "removed")
    html = make_client(conn).get("/scout", headers=basic()).text
    assert "Last exploration 2026-11-08 06:30 (Europe/Zurich), model model-x" in html
    assert "9 steps, 4 searches, 6 probes, 2 boards added, 31,200 tokens" in html
    assert "stopped: step limit reached" in html and "<p" in html and "Added Acme." in html
    assert "Acme AG" in html and "ashby / acme" in html
    assert "12 postings seen, 3 in Switzerland" in html and "Builds data tools in Zürich." in html
    assert "Title 7 | Zürich" in html and "Title 8" not in html  # at most 8 samples
    assert "Globex" in html and "lever / globex" in html
    assert 'name="action" value="remove"' in html and 'name="action" value="restore"' in html
    boards = {b["name"]: b["id"] for b in store.list_boards(conn)}
    assert f'action="/scout/boards/{boards["Acme AG"]}"' in html
    assert f'action="/scout/boards/{boards["Globex"]}"' in html
    assert "<script" not in html and "style=" not in html


@pytest.mark.db
def test_page_escapes_hostile_board_and_exploration_text(conn):
    run_id = finished_exploration(conn, report=HOSTILE, model=HOSTILE)
    store.add_board(
        conn, run_id, name=HOSTILE, ats="lever", board_id="x", extra={}, reason=HOSTILE,
        postings_seen=1, swiss_seen=1, sample_titles=[HOSTILE],
    )  # fmt: skip
    html = make_client(conn).get("/scout", headers=basic()).text
    assert "<script>alert" not in html and html.count("&lt;script&gt;alert(1)") >= 5


@pytest.mark.db
def test_page_works_without_the_explorer_tables(conn, seed):
    item = add_item(conn, seed, "Open job")
    conn.execute("DROP TABLE scout_boards")
    conn.execute("DROP TABLE scout_explorations")
    conn.commit()
    conn.execute("SET search_path TO test_jobfacts")  # as in test_web: no fall-through to public
    r = make_client(conn).get("/scout", headers=basic())
    assert r.status_code == 200 and "Open job" in r.text and "No scout run" not in r.text
    assert "No exploration recorded yet." in r.text and item


@pytest.mark.db
def test_page_works_without_any_scout_table(conn):
    for table in ("scout_boards", "scout_explorations", "scout_items", "scout_runs"):
        conn.execute(f"DROP TABLE {table}")
    conn.commit()
    conn.execute("SET search_path TO test_jobfacts")
    r = make_client(conn).get("/scout", headers=basic())
    assert r.status_code == 200
    assert "No scout run recorded yet." in r.text and "No exploration recorded yet." in r.text


def test_exploration_line_for_failed_and_running_runs():
    base = {
        "started_at": dt.datetime(2026, 11, 8, 5, 30, tzinfo=dt.UTC),
        "model": "m", "steps": None, "searches": None, "probes": None, "added": None,
        "input_tokens": None, "output_tokens": None, "note": None,
    }  # fmt: skip
    from jobfacts.web import app as webapp

    assert "still running" in webapp.scout_exploration_line({**base, "status": "running"})
    failed = webapp.scout_exploration_line({**base, "status": "failed", "steps": 2})
    assert "2 steps, 0 searches" in failed and failed.endswith("0 tokens, failed.")


@pytest.mark.db
@pytest.mark.parametrize(
    ("body", "start", "end"),
    [("action=remove", "added", "removed"), ("action=restore", "removed", "added")],
)
def test_post_removes_and_restores_a_board(conn, body, start, end):
    board = scout_board(conn, "Acme AG", "lever", "acme")
    store.set_board_status(conn, board, start)
    r = board_post(make_client(conn), board, body)
    assert r.status_code == 303 and r.headers["location"] == "/scout"
    assert board_status(conn, board) == end
    removed_at = conn.execute("SELECT removed_at FROM scout_boards").fetchone()[0]
    assert (removed_at is not None) == (end == "removed")


@pytest.mark.db
@pytest.mark.parametrize(
    "body",
    ["", "action=delete", "action=", "decision=remove", "action=remove&action=restore", "remove",
     "action=%ff"],
)  # fmt: skip
def test_post_with_a_bad_action_is_400_and_changes_nothing(conn, body):
    board = scout_board(conn, "Acme AG", "lever", "acme")
    assert board_post(make_client(conn), board, body).status_code == 400
    assert board_status(conn, board) == "added"


@pytest.mark.db
def test_post_with_a_large_body_is_400(conn):
    board = scout_board(conn, "Acme AG", "lever", "acme")
    client = make_client(conn)
    assert board_post(client, board, "action=remove&pad=" + "x" * 1000).status_code == 400
    assert board_status(conn, board) == "added"
    assert board_post(client, board, "action=remove&pad=" + "x" * 900).status_code == 303


@pytest.mark.db
def test_post_for_an_unknown_board_is_404_and_a_bad_id_is_422(conn):
    client = make_client(conn)
    assert board_post(client, 999_999).status_code == 404
    assert board_post(client, "abc").status_code == 422


@pytest.mark.db
@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "https://evil.example.test"},
        {"Origin": "null"},
    ],
)
def test_cross_site_board_posts_are_403(conn, headers):
    board = scout_board(conn, "Acme AG", "lever", "acme")
    assert board_post(make_client(conn), board, headers=headers).status_code == 403
    assert board_status(conn, board) == "added"


@pytest.mark.db
def test_same_origin_board_posts_pass_and_the_password_is_needed(conn):
    board = scout_board(conn, "Acme AG", "lever", "acme")
    headers = {"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"}
    client = make_client(conn)
    assert board_post(client, board, headers=headers).status_code == 303
    assert client.post(f"/scout/boards/{board}", content="action=restore").status_code == 401
    assert board_status(conn, board) == "removed"


@pytest.mark.db
@pytest.mark.parametrize(
    ("headers", "status", "end"),
    [
        # what a browser sends for the page's own form under `Referrer-Policy: no-referrer`
        ({"Sec-Fetch-Site": "same-origin", "Origin": "null"}, 303, "removed"),
        ({"Sec-Fetch-Site": "cross-site", "Origin": "http://testserver"}, 403, "added"),
        ({"Sec-Fetch-Site": "same-site", "Origin": "null"}, 403, "added"),
        ({"Origin": "null"}, 403, "added"),
        ({"Origin": "https://evil.example.test"}, 403, "added"),
    ],
)
def test_board_posts_as_browsers_send_them(conn, headers, status, end):
    board = scout_board(conn, "Acme AG", "lever", "acme")
    assert board_post(make_client(conn), board, headers=headers).status_code == status
    assert board_status(conn, board) == end


@pytest.mark.db
def test_the_item_form_still_works_next_to_the_board_form(conn, seed):
    item = add_item(conn, seed)
    client = make_client(conn)
    r = client.post(
        f"/scout/{item}",
        content="decision=yes",
        headers={"Content-Type": "application/x-www-form-urlencoded", **basic()},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert conn.execute("SELECT decision FROM scout_items").fetchone() == ("yes",)


# ---------- the daily step ----------


def daily_args(monkeypatch, chat):
    provider = next(p for p in providers.PROVIDERS if p.name == "deepseek")
    return profile_for(), provider, "model-x", chat


@pytest.fixture
def explorer_env(monkeypatch):
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    monkeypatch.setattr(probe, "probe", FakeProber([good()]))


@pytest.mark.db
def test_daily_explores_when_there_is_no_exploration(conn, monkeypatch, capsys, explorer_env):
    chat = FakeChat(
        [
            calls_reply(("probe_board", probe_args()), ("add_board", add_args())),
            final_reply("R" * 500),
        ]
    )
    totals = {}
    daily._scout_explore(conn, totals, *daily_args(monkeypatch, chat))
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "provider: deepseek, model: model-x"
    assert out[1] == "web search: off (BRAVE_API_KEY is not set)"
    assert out[2].startswith("explore: 2 steps, 0 searches, 1 probe, 1 board added (Acme AG)")
    assert out[3] == "report: " + "R" * 300  # the report is cut to 300 characters
    assert len(out) == 4 and totals == {"scout_boards": 1}
    assert len(scout_board_rows(conn)) == 1


@pytest.mark.db
def test_daily_does_not_repeat_the_provider_line_after_the_triage_part(
    conn, monkeypatch, capsys, explorer_env
):
    chat = FakeChat([final_reply("Nothing.")])
    totals = {"scout": 2}
    daily._scout_explore(conn, totals, *daily_args(monkeypatch, chat))
    assert "provider:" not in capsys.readouterr().out


@pytest.mark.db
def test_daily_skips_the_exploration_when_a_recent_ok_one_exists(
    conn, monkeypatch, capsys, explorer_env
):
    finished_exploration(conn)
    chat = FakeChat([])
    totals = {}
    daily._scout_explore(conn, totals, *daily_args(monkeypatch, chat))
    assert chat.calls == [] and totals == {} and "not due" in capsys.readouterr().out
    assert conn.execute("SELECT count(*) FROM scout_explorations").fetchone() == (1,)


@pytest.mark.db
def test_daily_explores_again_after_every_days_and_ignores_failed_runs(
    conn, monkeypatch, capsys, explorer_env
):
    run_id = finished_exploration(conn)
    conn.execute("UPDATE scout_explorations SET started_at = now() - interval '8 days'")
    chat = FakeChat([final_reply("Nothing.")])
    daily._scout_explore(conn, {}, *daily_args(monkeypatch, chat))
    assert len(chat.calls) == 1
    # a failed run counts for nothing: with only failed runs, one is due at once
    conn.execute("UPDATE scout_explorations SET status = 'failed'")
    conn.commit()
    chat = FakeChat([final_reply("Nothing.")])
    daily._scout_explore(conn, {}, *daily_args(monkeypatch, chat))
    assert len(chat.calls) == 1 and run_id


@pytest.mark.db
def test_daily_respects_the_every_days_setting(conn, monkeypatch, capsys, explorer_env):
    finished_exploration(conn)
    conn.execute("UPDATE scout_explorations SET started_at = now() - interval '3 days'")
    conn.commit()
    profile, provider, model, _ = daily_args(monkeypatch, None)
    profile = replace(profile, explore=ExploreLimits(every_days=2))
    chat = FakeChat([final_reply("Nothing.")])
    daily._scout_explore(conn, {}, profile, provider, model, chat)
    assert len(chat.calls) == 1


@pytest.mark.db
@pytest.mark.parametrize(
    ("ago", "runs"),
    [
        ("6 days 23 hours 50 minutes", True),
        ("6 days 11 hours 50 minutes", False),
        ("6 days", False),
    ],
)
def test_daily_explore_is_due_a_little_early(conn, monkeypatch, capsys, explorer_env, ago, runs):
    """A run that reaches the explorer a few minutes earlier than last week's must not wait
    another day: the weekly schedule has slack."""
    finished_exploration(conn)
    conn.execute("UPDATE scout_explorations SET started_at = now() - %s::interval", (ago,))
    conn.commit()
    chat = FakeChat([final_reply("Nothing.")])
    daily._scout_explore(conn, {}, *daily_args(monkeypatch, chat))  # every_days = 7
    assert len(chat.calls) == (1 if runs else 0)
    assert ("not due yet" in capsys.readouterr().out) is not runs


@pytest.mark.db
def test_daily_explore_never_fails_and_records_a_warning(conn, monkeypatch, capsys, explorer_env):
    chat = FakeChat([RuntimeError("secret detail")])
    totals = {}
    daily._scout_explore(conn, totals, *daily_args(monkeypatch, chat))
    out = capsys.readouterr().out
    assert "warning: explore skipped (RuntimeError)" in out and "secret detail" not in out
    assert totals == {"warnings": ["explore skipped (RuntimeError)"]}
    assert conn.execute("SELECT status FROM scout_explorations").fetchone() == ("failed",)
    # the connection is usable afterwards
    assert conn.execute("SELECT 1").fetchone() == (1,)


@pytest.mark.db
def test_daily_explore_skips_quietly_when_its_tables_are_missing(conn, monkeypatch, capsys):
    conn.execute("DROP TABLE scout_boards")
    conn.execute("DROP TABLE scout_explorations")
    conn.commit()
    conn.execute("SET search_path TO test_jobfacts")
    totals = {}
    daily._scout_explore(conn, totals, *daily_args(monkeypatch, FakeChat([])))
    assert "warning: explore skipped (UndefinedTable)" in capsys.readouterr().out
    assert totals == {"warnings": ["explore skipped (UndefinedTable)"]}


@pytest.mark.db
def test_the_whole_step_explores_even_when_the_triage_part_fails(
    conn, monkeypatch, capsys, tmp_path, explorer_env
):
    from jobfacts.scout import run

    conn.commit()  # the fixture's migrations are uncommitted; the failure below rolls back
    monkeypatch.setenv("JOBFACTS_SCOUT_PROFILE", str(write_profile(tmp_path)))
    chat = FakeChat([final_reply("Nothing more.")])
    fake_provider(monkeypatch, chat)

    def boom(*args, **kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(run, "run_scout", boom)
    totals = {}
    daily._scout(conn, totals)
    out = capsys.readouterr().out
    assert "warning: scout skipped (RuntimeError)" in out and "secret detail" not in out
    assert "explore: 1 step" in out and "report: Nothing more." in out
    assert totals == {"warnings": ["scout skipped (RuntimeError)"], "scout_boards": 0}


@pytest.mark.db
def test_the_whole_step_runs_both_parts(conn, monkeypatch, capsys, tmp_path, explorer_env):
    monkeypatch.setenv("JOBFACTS_SCOUT_PROFILE", str(write_profile(tmp_path)))
    chat = FakeChat([final_reply("Nothing more.")])
    fake_provider(monkeypatch, chat)
    totals = {}
    daily._scout(conn, totals)
    out = capsys.readouterr().out
    assert "scout: 0 candidates" in out and "explore: 1 step" in out
    assert out.count("provider: deepseek") == 1
    assert totals == {"scout": 0, "scout_boards": 0}


def test_the_whole_step_does_not_explore_without_a_profile(monkeypatch, capsys):
    monkeypatch.delenv("JOBFACTS_SCOUT_PROFILE", raising=False)
    monkeypatch.setattr(daily, "_scout_explore", lambda *a, **k: pytest.fail("explored"))
    daily._scout(SimpleNamespace(), {})
    assert "scout: off" in capsys.readouterr().out
    assert db  # (the import is used by other tests' monkeypatching)


def test_probe_reads_country_filter_systems_with_the_swiss_filter_only():
    """SmartRecruiters and Ashby are probed with country = CH (one request per posting on
    SmartRecruiters: an unfiltered probe of a large employer would be thousands of requests),
    and every posting that comes back counts as Swiss, however its location is written."""
    seen = {}

    def fetch(client, board_id, extra):
        seen[board_id] = extra
        return [Posting("1", "https://x.example/1", "Data Engineer", "Somewhere unusual")]

    fetchers = {"smartrecruiters": fetch, "ashby": fetch, "greenhouse": fetch}
    for ats, expected_extra, swiss in (
        ("smartrecruiters", {"country": "CH"}, 1),
        ("ashby", {"country": "CH"}, 1),
        ("greenhouse", {}, 0),
    ):
        found = probe.probe(ats, f"acme-{ats}", fetchers, client_factory)
        assert found.ok and seen[f"acme-{ats}"] == expected_extra
        assert (found.postings, found.swiss) == (1, swiss)
        assert probe.board_extra(ats) == expected_extra


# ---------- review fixes: bounded probes, time limit, usage, malformed replies, NUL, transactions


class Requests:
    """A MockTransport that records every request it receives and answers with `handler`."""

    def __init__(self, handler):
        self.urls = []

        def record(request):
            self.urls.append(str(request.url))
            return handler(request)

        self.transport = httpx.MockTransport(record)


@pytest.fixture
def real_client(monkeypatch):
    """The probe's own default client (probe.probe_client and http.make_client, unchanged)
    with only the transport replaced; also checks that probe() used the default factory."""
    from jobfacts.collect import http

    used = []

    def make_client(**options):
        used.append(options)
        return http.make_client(**{**options, "transport": state["requests"].transport})

    state = {"requests": None, "used": used}
    monkeypatch.setattr(probe, "make_client", make_client)

    def install(handler):
        state["requests"] = Requests(handler)
        return state["requests"]

    yield install
    assert used, "the probe did not build its client through the default factory"


def sr_page(request, total, country="ch"):
    offset = int(request.url.params["offset"])
    n = max(0, min(100, total - offset))
    content = [
        {"id": f"j{offset + i}", "name": f"Role {offset + i}", "location": {"city": "Zug",
         "country": country}}
        for i in range(n)
    ]  # fmt: skip
    return httpx.Response(200, json={"totalFound": total, "content": content})


def test_a_smartrecruiters_probe_reads_only_the_list_pages(real_client):
    def handler(request):
        if request.url.path.endswith("/postings"):
            return sr_page(request, 150)
        return httpx.Response(500)  # a detail request: must never be sent

    requests = real_client(handler)
    p = probe.probe("smartrecruiters", "Acme1")
    assert (p.ok, p.postings, p.swiss, p.too_large) == (True, 150, 150, None)
    assert len(requests.urls) == 2  # two list pages, no detail request
    assert all("/companies/Acme1/postings?" in u and "country=ch" in u for u in requests.urls)
    assert p.sample[0] == "Role 0 | Zug, CH"


def test_a_smartrecruiters_probe_stops_after_one_request_on_a_large_board(real_client):
    requests = real_client(lambda request: sr_page(request, probe.MAX_BOARD_POSTINGS + 500))
    p = probe.probe("smartrecruiters", "Acme1")
    assert len(requests.urls) == 1
    assert p.ok and p.postings == 2500 and p.too_large and "2500" in p.too_large


def test_a_smartrecruiters_board_at_the_cap_is_read_within_the_request_cap(real_client):
    requests = real_client(lambda request: sr_page(request, probe.MAX_BOARD_POSTINGS))
    p = probe.probe("smartrecruiters", "Acme1")
    assert (p.ok, p.postings, p.too_large) == (True, 2000, None)
    assert len(requests.urls) == 20 <= probe.MAX_PROBE_REQUESTS


def test_the_smartrecruiters_collector_still_reads_every_detail():
    from jobfacts.collect.boards import smartrecruiters

    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path.endswith("/postings"):
            return sr_page(request, 3)
        return httpx.Response(200, json={"jobAd": {"sections": {"a": {"text": "<p>Hi.</p>"}}}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        postings = smartrecruiters.fetch(client, "Acme1", {})
    assert len(postings) == 3 and all(p.description_text == "Hi." for p in postings)
    assert len(seen) == 4  # one list page, three detail requests


def test_the_request_over_the_cap_is_never_sent(real_client):
    requests = real_client(lambda request: httpx.Response(200, json={}))

    def greedy(client, board_id, extra):
        for i in range(probe.MAX_PROBE_REQUESTS + 10):
            client.get(f"https://boards-api.greenhouse.io/v1/boards/acme/jobs?page={i}")
        return []

    p = probe.probe("greenhouse", "acme", {"greenhouse": greedy})
    assert len(requests.urls) == probe.MAX_PROBE_REQUESTS
    assert not p.ok and f"more than {probe.MAX_PROBE_REQUESTS} requests" in p.error


def test_retries_count_as_requests(real_client, monkeypatch):
    from jobfacts.collect import http

    monkeypatch.setattr(http.time, "sleep", lambda seconds: None)
    requests = real_client(lambda request: httpx.Response(503))

    def retrying(client, board_id, extra):
        for _ in range(probe.MAX_PROBE_REQUESTS):
            with contextlib.suppress(httpx.HTTPStatusError):
                http.get_json(client, "https://boards-api.greenhouse.io/v1/boards/acme/jobs")
        return []

    p = probe.probe("greenhouse", "acme", {"greenhouse": retrying})
    assert len(requests.urls) == probe.MAX_PROBE_REQUESTS and not p.ok


def test_the_probe_follows_no_redirect(real_client):
    def handler(request):
        if request.url.host == "acme.recruitee.com":
            return httpx.Response(301, headers={"Location": "http://127.0.0.1:5432/internal"})
        return httpx.Response(200, json={"offers": []})

    requests = real_client(handler)
    p = probe.probe("recruitee", "acme")
    assert requests.urls == ["https://acme.recruitee.com/api/offers/"]
    assert not p.ok and p.error == "redirected (HTTP 301); not followed"


def test_the_collector_client_still_follows_redirects():
    from jobfacts.collect import http

    with http.make_client() as client:
        assert client.follow_redirects is True
    with http.make_client(follow_redirects=False) as client:
        assert client.follow_redirects is False


def test_a_full_teamtailor_read_is_too_large():
    from jobfacts.collect.boards import teamtailor

    full = [posting("T", "Zürich", n) for n in range(teamtailor.MAX_PAGES * teamtailor.PAGE_SIZE)]
    p = probe.probe("teamtailor", "acme", {"teamtailor": fetcher_of(full)}, client_factory)
    assert p.ok and p.too_large and "may have more" in p.too_large
    p = probe.probe("teamtailor", "acme", {"teamtailor": fetcher_of(full[:-1])}, client_factory)
    assert p.ok and p.too_large is None


def test_any_board_over_the_cap_is_too_large():
    many = [posting("T", "Zürich", n) for n in range(probe.MAX_BOARD_POSTINGS + 1)]
    p = probe.probe("greenhouse", "acme", {"greenhouse": fetcher_of(many)}, client_factory)
    assert p.ok and "2001 postings" in p.too_large


@pytest.mark.db
def test_a_too_large_board_is_reported_and_refused(conn):
    big = Probe("smartrecruiters", "Acme1", True, 2500, too_large="the board reports 2500 postings")
    out = add_answer(conn, [big], add_args("smartrecruiters", "Acme1"))
    assert out["added"] is False and "too large" in out["why"] and "2500" in out["why"]
    _, chat, _ = run_explorer(
        conn, [calls_reply(("probe_board", probe_args("smartrecruiters", "Acme1"))), final_reply()],
        [big],
    )  # fmt: skip
    answer = tool_outputs(chat)[0]
    assert (
        answer["exists"]
        and "2500" in answer["too_large"]
        and "cannot be added" in answer["too_large"]
    )
    assert scout_board_rows(conn) == []


# -- the time limit --


def test_max_minutes_default_bounds_and_errors():
    assert ExploreLimits().max_minutes == 20
    assert (
        scout_profile.parse('summary = "a"\n[explore]\nmax_minutes = 1\n').explore.max_minutes == 1
    )
    assert (
        scout_profile.parse('summary = "a"\n[explore]\nmax_minutes = 120\n').explore.max_minutes
        == 120
    )
    for bad in ("0", "121", "true", "2.5"):
        with pytest.raises(ProfileError, match="explore.max_minutes"):
            scout_profile.parse(f'summary = "a"\n[explore]\nmax_minutes = {bad}\n')


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class SlowProber(FakeProber):
    """Each probe of a board in `slow` moves the clock on by `seconds`."""

    def __init__(self, clock, boards, slow, seconds):
        super().__init__(boards)
        self.clock, self.slow, self.seconds = clock, slow, seconds

    def __call__(self, ats, board_id):
        if board_id in self.slow:
            self.clock.now += self.seconds
        return super().__call__(ats, board_id)


def timed_run(conn, replies, prober, clock, minutes=1):
    chat = FakeChat(replies)
    profile = replace(profile_for(), explore=ExploreLimits(max_minutes=minutes))
    result = explore.explore(conn, profile, Explorer(chat, "m", None, None, prober, clock), "p")
    return result, chat


@pytest.mark.db
def test_the_time_limit_stops_before_a_model_call(conn):
    clock = Clock()
    prober = SlowProber(clock, [good()], {"acme"}, 60)
    replies = [calls_reply(("probe_board", probe_args())), final_reply("never asked")]
    result, chat = timed_run(conn, replies, prober, clock)
    assert len(chat.calls) == 1 and result.note == "stopped: time limit reached"
    row = conn.execute("SELECT status, note, steps FROM scout_explorations").fetchone()
    assert row == ("ok", "stopped: time limit reached", 1)


@pytest.mark.db
def test_the_time_limit_stops_between_two_tool_calls_of_one_turn(conn):
    clock = Clock()
    boards = [good(), good(board_id="globex"), good(board_id="initech")]
    prober = SlowProber(clock, boards, {"globex"}, 61)
    replies = [
        calls_reply(("probe_board", probe_args())),
        calls_reply(
            ("add_board", add_args()),
            ("probe_board", probe_args(board_id="globex")),
            ("probe_board", probe_args(board_id="initech")),
        ),
        final_reply("never asked"),
    ]
    result, chat = timed_run(conn, replies, prober, clock)
    assert prober.calls == [("greenhouse", "acme"), ("greenhouse", "globex")]  # not initech
    assert len(chat.calls) == 2 and result.note == "stopped: time limit reached"
    assert result.added == ["Acme AG"] and len(scout_board_rows(conn)) == 1
    assert conn.execute("SELECT status FROM scout_explorations").fetchone() == ("ok",)


@pytest.mark.db
def test_the_time_limit_is_checked_before_the_first_model_call(conn):
    times = iter([0.0, 61.0])  # the deadline is set at 0; the first check comes after it
    result, chat = timed_run(conn, [final_reply()], FakeProber(), lambda: next(times))
    assert chat.calls == [] and result.note == "stopped: time limit reached"


# -- usage --


@pytest.mark.db
def test_a_provider_without_usage_is_stopped_by_the_budget(conn):
    replies = [
        calls_reply(("probe_board", probe_args(board_id=f"b{i}")), usage=None) for i in range(5)
    ]
    result, chat, _ = run_explorer(conn, replies, limits=ExploreLimits(max_tokens=2000))
    assert result.note == "stopped: token budget reached" and len(chat.calls) < 5
    assert result.input_tokens + result.output_tokens >= 2000


@pytest.mark.db
def test_a_missing_prompt_count_is_estimated_and_a_present_completion_count_kept(conn):
    result, chat, _ = run_explorer(conn, [final_reply("done", usage=(None, 7))])
    sent = {"messages": chat.calls[0]["messages"], "tools": chat.calls[0]["tools"]}
    assert result.input_tokens == -(-len(json.dumps(sent, ensure_ascii=False)) // 3)
    assert result.output_tokens == 7


# -- malformed replies --


def response(choices, usage=None):
    return SimpleNamespace(choices=choices, usage=usage)


def choice(message, finish_reason="stop"):
    return SimpleNamespace(message=message, finish_reason=finish_reason)


def last_row(conn):
    return conn.execute(
        "SELECT status, note, finished_at IS NOT NULL FROM scout_explorations"
    ).fetchone()


@pytest.mark.db
@pytest.mark.parametrize("bad", [response([]), response(None), response([choice(None)])])
def test_a_reply_without_a_message_fails_the_run_cleanly(conn, bad):
    replies = [calls_reply(("probe_board", probe_args()), ("add_board", add_args())), bad]
    with pytest.raises(explore.ExplorationFailed, match="malformed reply") as raised:
        run_explorer(conn, replies, [good()])
    assert last_row(conn) == ("failed", "stopped: malformed reply", True)
    assert len(scout_board_rows(conn)) == 1  # the board added before stays
    assert raised.value.result.added == ["Acme AG"] and raised.value.result.steps == 2


@pytest.mark.db
@pytest.mark.parametrize(
    "function",
    [None, SimpleNamespace(name=None, arguments="{}"), SimpleNamespace(name="x", arguments={})],
)
def test_a_tool_call_without_a_usable_function_is_answered_and_the_loop_goes_on(conn, function):
    broken = SimpleNamespace(id="call_9", function=function)
    message = SimpleNamespace(content=None, tool_calls=[broken])
    replies = [response([choice(message)]), final_reply("done")]
    result, chat, _ = run_explorer(conn, replies)
    assert tool_outputs(chat) == [{"error": "malformed tool call"}]
    assistant = chat.calls[1]["messages"][2]
    call = assistant["tool_calls"][0]
    assert call["id"] == "call_9" and isinstance(call["function"]["name"], str)
    assert isinstance(call["function"]["arguments"], str)
    assert result.report == "done" and last_row(conn) == ("ok", None, True)


@pytest.mark.db
def test_a_tool_call_without_an_id_fails_the_run(conn):
    no_id = SimpleNamespace(id=None, function=SimpleNamespace(name="probe_board", arguments="{}"))
    message = SimpleNamespace(
        content=None, tool_calls=[tool_call("probe_board", probe_args(), "c1"), no_id]
    )
    with pytest.raises(explore.ExplorationFailed):
        run_explorer(conn, [response([choice(message)])], [good()])
    assert last_row(conn) == ("failed", "stopped: malformed reply", True)


@pytest.mark.db
def test_a_reply_cut_off_without_tool_calls_fails_the_run(conn):
    message = SimpleNamespace(content="I added Acme and then I was about to", tool_calls=None)
    with pytest.raises(explore.ExplorationFailed, match="cut off"):
        run_explorer(conn, [response([choice(message, "length")])])
    assert last_row(conn) == ("failed", "stopped: reply cut off", True)


@pytest.mark.db
def test_daily_reports_a_malformed_reply_as_a_warning_and_explores_again(
    conn, monkeypatch, capsys, explorer_env
):
    totals = {}
    daily._scout_explore(conn, totals, *daily_args(monkeypatch, FakeChat([response([])])))
    out = capsys.readouterr().out
    assert "warning: explore failed (stopped: malformed reply)" in out
    assert totals == {"warnings": ["explore failed (stopped: malformed reply)"]}
    assert store.last_ok_exploration_at(conn) is None  # so the next daily run explores again


@pytest.mark.db
def test_daily_counts_the_boards_added_before_a_failed_reply(
    conn, monkeypatch, capsys, explorer_env
):
    monkeypatch.setattr(probe, "probe", FakeProber([good()]))
    chat = FakeChat(
        [calls_reply(("probe_board", probe_args()), ("add_board", add_args())), response([])]
    )
    totals = {}
    daily._scout_explore(conn, totals, *daily_args(monkeypatch, chat))
    out = capsys.readouterr().out
    assert "1 board added (Acme AG)" in out  # the run's line is still printed
    assert "warning: explore failed (stopped: malformed reply)" in out
    assert totals == {"warnings": ["explore failed (stopped: malformed reply)"], "scout_boards": 1}


# -- NUL characters --


@pytest.mark.db
def test_nul_characters_are_dropped_from_an_added_board(conn):
    found = Probe("greenhouse", "acme", True, 3, 1, ["Data\x00 Engineer | Zürich"])
    out = add_answer(conn, [found], add_args(name="Ac\x00me AG", reason="Fits\x00 well."))
    assert out == {"added": True}
    row = scout_board_rows(conn)[0]
    assert (row[0], row[4], row[7]) == ("Acme AG", "Fits well.", ["Data Engineer | Zürich"])


@pytest.mark.db
def test_a_closing_report_with_a_nul_character_ends_the_run_ok(conn):
    result, _, _ = run_explorer(conn, [final_reply("Added\x00 nothing.")])
    row = conn.execute("SELECT status, report FROM scout_explorations").fetchone()
    assert row == ("ok", "Added nothing.")


@pytest.mark.db
def test_the_store_drops_nul_characters_inside_json_values(conn):
    run_id = store.start_exploration(conn, "p\x00", "m")
    store.add_board(
        conn, run_id, name="A", ats="lever", board_id="a", extra={"k\x00": ["v\x00"]},
        reason="r", postings_seen=1, swiss_seen=1, sample_titles=[],
    )  # fmt: skip
    assert conn.execute("SELECT extra FROM scout_boards").fetchone() == ({"k": ["v"]},)
    assert conn.execute("SELECT provider FROM scout_explorations").fetchone() == ("p",)


@pytest.mark.db
def test_a_closing_report_with_half_a_character_ends_the_run_ok(conn):
    # "\ud800" is half of a two-part character (a lone surrogate): JSON can carry it, UTF-8
    # and so PostgreSQL cannot, and the write of the report must not leave the run "running"
    result, _, _ = run_explorer(conn, [final_reply("Done \ud800 here.")])
    assert result.report == "Done \ud800 here."
    row = conn.execute("SELECT status, report FROM scout_explorations").fetchone()
    assert row == ("ok", "Done ? here.")


# -- transactions --


@pytest.mark.db
def test_no_transaction_is_open_during_a_model_call(conn):
    from psycopg.pq import TransactionStatus

    states = []

    class Recording(FakeChat):
        def _create(self, **kwargs):
            states.append(conn.info.transaction_status)
            return super()._create(**kwargs)

    chat = Recording(
        [
            calls_reply(("web_search", {"query": "acme"})),
            calls_reply(("probe_board", probe_args())),
            calls_reply(("add_board", add_args()), ("probe_board", probe_args(board_id="globex"))),
            final_reply("done"),
        ]
    )
    found = [SearchResult("Acme jobs", "https://boards.greenhouse.io/acme", "")]
    explorer = Explorer(chat, "m", None, FakeSearcher(found), FakeProber([good()]))
    result = explore.explore(conn, profile_for(), explorer, "p")
    assert result.added == ["Acme AG"] and len(states) == 4
    assert states == [TransactionStatus.IDLE] * 4
