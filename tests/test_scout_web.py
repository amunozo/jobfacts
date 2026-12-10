import pytest

from jobfacts import search
from jobfacts.scout import store
from jobfacts.scout.gather import Candidate
from jobfacts.scout.triage import Verdict
from jobfacts.web import app as webapp
from test_scout import posting_text
from test_search import Seed
from test_web import basic, make_client

HOSTILE = "<script>alert(1)</script>"


@pytest.fixture
def seed(conn):
    return Seed(conn)


def add_item(conn, seed, title="Data Engineer", fit="strong", summary="Fits well.", quotes=("q",)):
    """One stored verdict for a new posting; returns the item id."""
    pid = seed.add(title=title, cantons=("ZH",))
    run = conn.execute("SELECT id FROM scout_runs LIMIT 1").fetchone()
    run_id = run[0] if run else store.start_run(conn, "prov", "model-x")
    hit = search.Hit(pid, title, "Acme", "u", "", "", [], [], "", "", "", "", "", None, 0.0)
    candidate = Candidate(hit, "h", posting_text())
    store.save_item(conn, run_id, candidate, "k", Verdict(fit, summary, list(quotes), 1, 2))
    conn.commit()
    return conn.execute("SELECT max(id) FROM scout_items").fetchone()[0]


def decision(conn, item_id):
    return conn.execute("SELECT decision FROM scout_items WHERE id = %s", (item_id,)).fetchone()[0]


def post(client, item_id, body="decision=yes", headers=None, **kw):
    return client.post(
        f"/scout/{item_id}",
        content=body,
        headers={"Content-Type": "application/x-www-form-urlencoded", **basic(), **(headers or {})},
        follow_redirects=False,
        **kw,
    )


# ---------- the origin check (pure) ----------


@pytest.mark.parametrize(
    ("site", "origin", "host", "allowed"),
    [
        # What a browser sends for a form on this site: the page's `Referrer-Policy: no-referrer`
        # makes it send `Origin: null`, and `Sec-Fetch-Site` vouches for the origin.
        ("same-origin", "null", "jobs.example.test", True),
        ("same-origin", None, "jobs.example.test", True),
        ("SAME-ORIGIN", "https://jobs.example.test", "jobs.example.test", True),
        ("same-origin", "https://evil.example.test", "jobs.example.test", True),
        # any other Sec-Fetch-Site is refused, whatever Origin says
        ("cross-site", None, "jobs.example.test", False),
        ("cross-site", "null", "jobs.example.test", False),
        ("cross-site", "https://jobs.example.test", "jobs.example.test", False),
        ("same-site", None, "jobs.example.test", False),
        ("same-site", "https://jobs.example.test", "jobs.example.test", False),
        ("", None, "jobs.example.test", False),
        ("garbage", "https://jobs.example.test", "jobs.example.test", False),
        # no Sec-Fetch-Site (or `none`): the Origin check
        (None, None, "jobs.example.test", True),
        ("none", None, "jobs.example.test", True),
        ("none", "null", "jobs.example.test", False),
        ("none", "https://evil.example.test", "jobs.example.test", False),
        (None, "https://jobs.example.test", "jobs.example.test", True),
        (None, "http://localhost:8000", "localhost:8000", True),
        (None, "https://evil.example.test", "jobs.example.test", False),
        (None, "https://jobs.example.test:8443", "jobs.example.test", False),
        (None, "null", "jobs.example.test", False),
        (None, "", "jobs.example.test", False),
        (None, "https://jobs.example.test", None, False),
    ],
)
def test_same_site_post(site, origin, host, allowed):
    assert webapp.same_site_post(site, origin, host) is allowed


# ---------- password ----------


def test_scout_needs_the_password_for_get_and_post():
    client = make_client()
    assert client.get("/scout").status_code == 401
    assert client.get("/scout", headers=basic("wrong")).status_code == 401
    r = client.post("/scout/1", content="decision=yes")
    assert r.status_code == 401
    assert (
        client.post("/scout/1", content="decision=yes", headers=basic("wrong")).status_code == 401
    )


# ---------- the page ----------


@pytest.mark.db
def test_scout_page_without_a_run(conn):
    r = make_client(conn).get("/scout", headers=basic())
    assert r.status_code == 200
    assert "No scout run recorded yet." in r.text and "Nothing to decide." in r.text
    assert 'href="/scout"' in r.text and "<details>" in r.text and "Not a fit (0)" in r.text
    assert "unsafe" not in r.headers["Content-Security-Policy"]


@pytest.mark.db
def test_scout_page_without_the_tables(conn):
    conn.execute("DROP TABLE scout_items")
    conn.execute("DROP TABLE scout_runs")
    conn.execute("SET search_path TO test_jobfacts")  # as in test_web: no fall-through to public
    r = make_client(conn).get("/scout", headers=basic())
    assert r.status_code == 200 and "No scout run recorded yet." in r.text


@pytest.mark.db
def test_scout_page_groups_and_orders_the_items(conn, seed):
    add_item(conn, seed, "possible old", "possible")
    strong = add_item(conn, seed, "strong one", "strong")
    add_item(conn, seed, "possible new", "possible")
    yes = add_item(conn, seed, "decided yes", "possible")
    no = add_item(conn, seed, "decided no", "strong")
    add_item(conn, seed, "not for me", "no")
    store.set_decision(conn, yes, "yes")
    store.set_decision(conn, no, "no")
    assert strong
    html = make_client(conn).get("/scout", headers=basic()).text
    to_decide, rest = html.split('<h2 class="group-title">Yes (', 1)
    assert "To decide (3)" in to_decide
    positions = [to_decide.index(t) for t in ("strong one", "possible new", "possible old")]
    assert positions == sorted(positions)  # strong first, then newest
    assert "decided yes" not in to_decide and "not for me" not in to_decide
    yes_part, rest = rest.split("No (", 1)
    assert "decided yes" in yes_part and "decided no" not in yes_part
    no_part, details = rest.split("<details>", 1)
    assert "decided no" in no_part
    assert "Not a fit (1)" in details and "not for me" in details
    assert "decided no" not in details


@pytest.mark.db
def test_scout_page_lists_every_item_to_decide_beyond_the_cap(conn, seed, monkeypatch):
    """Undecided items never fall off the page; the cap applies only to the other groups."""
    monkeypatch.setattr(webapp, "SCOUT_ITEMS_SHOWN", 2)
    for n in range(4):
        add_item(conn, seed, f"open {n}", "possible")
    store.set_decision(conn, add_item(conn, seed, "decided", "strong"), "yes")
    for n in range(3):
        add_item(conn, seed, f"misfit {n}", "no")
    html = make_client(conn).get("/scout", headers=basic()).text
    assert "To decide (4)" in html and all(f"open {n}" in html for n in range(4))
    assert "Yes (0)" in html and "Not a fit (2)" in html  # the two newest of the rest
    assert "misfit 2" in html and "misfit 1" in html and "misfit 0" not in html


@pytest.mark.db
def test_scout_page_shows_the_item_and_the_forms(conn, seed):
    open_id = add_item(
        conn, seed, "Open job", "strong", "Good match for the profile.", ("Hybrid work.",)
    )
    done_id = add_item(conn, seed, "Done job", "possible")
    store.set_decision(conn, done_id, "yes")
    html = make_client(conn).get("/scout", headers=basic()).text
    assert 'href="https://x/1"' in html and "Open job" in html and "Acme" in html
    assert "Good match for the profile." in html and "<blockquote>Hybrid work.</blockquote>" in html
    assert 'class="fit strong"' in html
    assert f'action="/scout/{open_id}"' in html and 'value="yes"' in html and 'value="no"' in html
    assert f'action="/scout/{done_id}"' in html and 'value="clear">Undo' in html
    assert "posting closed" not in html and "text changed" not in html
    assert "<script" not in html and "style=" not in html and "onclick" not in html


@pytest.mark.db
def test_scout_page_notes_closed_and_changed_postings(conn, seed):
    a = add_item(conn, seed, "closing")
    b = add_item(conn, seed, "changing")
    conn.execute("UPDATE postings SET closed_at = now() WHERE title = 'closing'")
    conn.execute("UPDATE postings SET content_hash = 'new' WHERE title = 'changing'")
    html = make_client(conn).get("/scout", headers=basic()).text
    assert html.count("posting closed") == 1
    assert html.count("posting text changed since this verdict") == 1
    assert a and b


@pytest.mark.db
def test_scout_page_describes_the_last_run(conn, seed):
    add_item(conn, seed)
    conn.execute(
        "UPDATE scout_runs SET started_at = '2026-11-08T05:30:00+00', status = 'ok', triaged = 7, "
        "input_tokens = 12000, output_tokens = 3400, note = 'stopped: token budget reached'"
    )
    html = make_client(conn).get("/scout", headers=basic()).text
    assert "Last scout run 2026-11-08 06:30 (Europe/Zurich)" in html  # winter: UTC+1
    assert "model model-x" in html and "7 verdicts, 15,400 tokens" in html
    assert "stopped: token budget reached" in html


@pytest.mark.db
def test_scout_page_escapes_hostile_text_and_does_not_link_unsafe_urls(conn, seed):
    item = add_item(conn, seed, HOSTILE, "possible", HOSTILE, (HOSTILE,))
    conn.execute("UPDATE postings SET url = 'javascript:alert(1)'")
    conn.execute("UPDATE scout_runs SET model = %s", (HOSTILE,))
    html = make_client(conn).get("/scout", headers=basic()).text
    assert "<script>alert" not in html and html.count("&lt;script&gt;alert(1)") >= 4
    assert "javascript:" not in html and "<a href" not in html.split("</header>", 1)[1]
    assert item


def test_run_line_for_failed_and_running_runs():
    import datetime as dt

    base = {
        "started_at": dt.datetime(2026, 11, 8, 5, 30, tzinfo=dt.UTC),
        "model": "m",
        "triaged": None,
        "input_tokens": None,
        "output_tokens": None,
        "note": None,
    }
    assert "still running" in webapp.scout_run_line({**base, "status": "running"})
    failed = webapp.scout_run_line({**base, "status": "failed", "triaged": 2, "input_tokens": 5})
    assert "2 verdicts, 5 tokens, failed." in failed


# ---------- the decision form ----------


@pytest.mark.db
@pytest.mark.parametrize(
    ("body", "expected"), [("decision=yes", "yes"), ("decision=no", "no"), ("decision=clear", None)]
)
def test_post_sets_the_decision_and_redirects(conn, seed, body, expected):
    item = add_item(conn, seed)
    store.set_decision(conn, item, "no" if expected is None else None)
    r = post(make_client(conn), item, body)
    assert r.status_code == 303 and r.headers["location"] == "/scout"
    assert decision(conn, item) == expected
    if expected is not None:
        assert conn.execute(
            "SELECT decided_at IS NOT NULL FROM scout_items WHERE id = %s", (item,)
        ).fetchone() == (True,)


@pytest.mark.db
@pytest.mark.parametrize(
    "body",
    [
        "",
        "decision=maybe",
        "decision=",
        "other=yes",
        "decision=yes&decision=no",
        "yes",
        "decision=%ff",
    ],
)
def test_post_with_a_bad_decision_is_400_and_changes_nothing(conn, seed, body):
    item = add_item(conn, seed)
    assert post(make_client(conn), item, body).status_code == 400
    assert decision(conn, item) is None


@pytest.mark.db
def test_post_with_a_large_body_is_400(conn, seed):
    item = add_item(conn, seed)
    client = make_client(conn)
    assert post(client, item, "decision=yes&pad=" + "x" * 1000).status_code == 400
    assert decision(conn, item) is None
    assert post(client, item, "decision=yes&pad=" + "x" * 900).status_code == 303


@pytest.mark.db
def test_post_for_an_unknown_item_is_404_and_a_bad_id_is_422(conn):
    client = make_client(conn)
    assert post(client, 999_999).status_code == 404
    assert post(client, "abc").status_code == 422


@pytest.mark.db
@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "cross-site", "Origin": "http://testserver"},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "same-site", "Origin": "null"},
        {"Origin": "https://evil.example.test"},
        {"Origin": "null"},
    ],
)
def test_cross_site_posts_are_403(conn, seed, headers):
    item = add_item(conn, seed)
    assert post(make_client(conn), item, headers=headers).status_code == 403
    assert decision(conn, item) is None


@pytest.mark.db
def test_same_origin_posts_pass(conn, seed):
    """Exactly what a browser sends for the page's own form under `no-referrer`."""
    item = add_item(conn, seed)
    headers = {"Sec-Fetch-Site": "same-origin", "Origin": "null"}
    assert post(make_client(conn), item, headers=headers).status_code == 303
    assert decision(conn, item) == "yes"


@pytest.mark.db
def test_api_scout_returns_json_groups_runs_and_boards(conn, seed):
    open_id = add_item(conn, seed, "Open ML Role", "strong", "Strong match.", ("Remote CH.",))
    done_id = add_item(conn, seed, "Decided Role", "possible")
    store.set_decision(conn, done_id, "yes")
    exp_id = store.start_exploration(conn, "prov", "model-x")
    store.add_board(
        conn,
        exp_id,
        name="Example Corp",
        ats="ashby",
        board_id="examplecorp",
        extra={},
        reason="Swiss AI team",
        postings_seen=5,
        swiss_seen=2,
        sample_titles=["ML Engineer"],
    )
    store.finish_exploration(
        conn,
        exp_id,
        status="ok",
        steps=2,
        searches=1,
        probes=1,
        added=1,
        input_tokens=10,
        output_tokens=5,
        note="done",
        report="Added one board.",
    )
    client = make_client(conn)
    assert client.get("/api/scout").status_code == 401
    r = client.get("/api/scout", headers=basic())
    assert r.status_code == 200
    body = r.json()
    assert [i["id"] for i in body["groups"]["to_decide"]] == [open_id]
    assert [i["id"] for i in body["groups"]["yes"]] == [done_id]
    assert body["last_run"]["model"] == "model-x"
    assert isinstance(body["last_run"]["started_at"], str)
    assert body["last_exploration"]["added"] == 1
    assert [b["name"] for b in body["boards"]] == ["Example Corp"]


@pytest.mark.db
def test_api_scout_without_tables_returns_empty_payload(conn):
    conn.execute("DROP TABLE scout_boards")
    conn.execute("DROP TABLE scout_explorations")
    conn.execute("DROP TABLE scout_items")
    conn.execute("DROP TABLE scout_runs")
    conn.execute("SET search_path TO test_jobfacts")
    r = make_client(conn).get("/api/scout", headers=basic())
    assert r.status_code == 200
    assert r.json() == {
        "groups": {"to_decide": [], "yes": [], "no": [], "not_a_fit": []},
        "last_run": None,
        "last_exploration": None,
        "boards": [],
    }
