import pytest

from jobfacts import cli, daily, monitor

REAL_EMBED_STEP = daily._embed
REAL_SCOUT_STEP = daily._scout


@pytest.fixture(autouse=True)
def no_run_table(monkeypatch):
    """These tests use a fake connection; recording runs is tested in test_monitor.py."""
    monkeypatch.setattr(monitor, "start_run", lambda conn: 1)
    monkeypatch.setattr(monitor, "finish_run", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def no_explore_part(monkeypatch):
    """The tests of the scout step below use a fake connection that cannot run the explorer's
    SQL; the explorer part of the step is tested in test_scout_explore.py."""
    monkeypatch.setattr(daily, "_scout_explore", lambda *a, **k: None)


class Done:
    returncode = 0


def fake_steps(monkeypatch, calls, fail=None):
    def make(name):
        def step(conn, totals):
            calls.append(name)
            if name == fail:
                raise RuntimeError("boom")
            if name == "collect":
                totals.update(new=3, closed=1)
            if name == "relevance":
                totals.update(relevant=2)
            if name == "extract":
                totals.update(extracted=2, errors=0, cost=0.004)
            if name == "embed":
                totals.update(embedded=5)
            if name == "scout":
                totals.update(scout=2)

        return step

    for name in ("migrate", "collect", "private", "relevance", "extract", "embed", "scout"):
        monkeypatch.setattr(daily, f"_{name}", make(name))
    monkeypatch.setattr(daily, "ensure_database", lambda: calls.append("db"))
    monkeypatch.setattr(daily, "open_postings", lambda conn: 10)
    monkeypatch.setattr(daily.db, "connect", lambda: FakeConn())


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def rollback(self):
        pass


def test_order_and_summary(monkeypatch, capsys):
    calls = []
    fake_steps(monkeypatch, calls)
    assert daily.run_daily() == 0
    assert calls == [
        "db",
        "migrate",
        "collect",
        "private",
        "relevance",
        "extract",
        "embed",
        "scout",
    ]
    assert (
        "daily: 10 open postings (+3 new, 1 closed), 2 relevant newly scored, "
        "2 extracted, 5 embedded, 0 errors, $0.004" in capsys.readouterr().out
    )


def test_stops_at_first_failure_and_names_step(monkeypatch, capsys):
    calls = []
    fake_steps(monkeypatch, calls, fail="collect")
    assert daily.run_daily() == 1
    assert calls == ["db", "migrate", "collect"]
    assert "step 'collect' failed: RuntimeError: boom" in capsys.readouterr().out


def test_skip_collect(monkeypatch):
    calls = []
    fake_steps(monkeypatch, calls)
    assert daily.run_daily(skip_collect=True) == 0
    assert calls == ["db", "migrate", "private", "relevance", "extract", "embed", "scout"]


def test_cli_flag(monkeypatch):
    seen = []
    monkeypatch.setattr(
        daily, "run_daily", lambda skip_collect=False: seen.append(skip_collect) or 0
    )
    assert cli.main(["daily", "--skip-collect"]) == 0
    assert seen == [True]


def test_database_already_up_does_not_start_docker():
    ran = []
    assert daily.ensure_database(lambda: True, lambda *a, **k: ran.append(a)) is False
    assert ran == []


def test_starts_docker_when_unreachable_then_waits(tmp_path):
    answers = iter([False, False, False, True])
    ran, slept = [], []

    def run(cmd, cwd):
        ran.append((cmd, cwd))
        return Done()

    started = daily.ensure_database(lambda: next(answers), run, slept.append, tmp_path)
    assert started is True
    assert ran == [(["docker", "compose", "up", "-d"], tmp_path)]
    assert len(slept) == 2


def test_database_never_comes_up(tmp_path):
    with pytest.raises(daily.StepFailed, match="not reachable"):
        daily.ensure_database(lambda: False, lambda *a, **k: Done(), lambda s: None, tmp_path, 6)


def test_no_db_start_waits_without_docker(monkeypatch):
    monkeypatch.setenv("JOBFACTS_NO_DB_START", "1")
    answers = iter([False, False, True])
    ran, slept = [], []
    started = daily.ensure_database(
        lambda: next(answers), lambda *a, **k: ran.append(a), slept.append
    )
    assert started is False
    assert ran == []
    assert len(slept) == 2


def test_no_db_start_gives_up_without_docker(monkeypatch):
    monkeypatch.setenv("JOBFACTS_NO_DB_START", "1")
    ran = []
    with pytest.raises(daily.StepFailed, match="not reachable"):
        daily.ensure_database(
            lambda: False, lambda *a, **k: ran.append(a), lambda s: None, timeout=6
        )
    assert ran == []


def test_docker_failure_names_database_step(tmp_path):
    bad = type("Bad", (), {"returncode": 1})()
    with pytest.raises(daily.StepFailed) as e:
        daily.ensure_database(lambda: False, lambda *a, **k: bad, lambda s: None, tmp_path)
    assert e.value.step == "database"


class BrokenEmbedder:
    alias, model = "mistral", "mistral-embed"

    def embed_documents(self, texts):
        raise RuntimeError("API down")


class RecordingConn(FakeConn):
    rolled_back = 0

    def rollback(self):
        self.rolled_back += 1


def test_embed_step_warns_and_continues_without_a_key(monkeypatch, capsys):
    def no_key(alias):
        raise KeyError("MISTRAL_API_KEY")

    monkeypatch.setattr(daily.embed, "make_embedder", no_key)
    totals = {"cost": 0.004}
    conn = RecordingConn()
    daily._embed(conn, totals)
    out = capsys.readouterr().out
    assert "warning: embedding skipped (KeyError: 'MISTRAL_API_KEY')" in out
    assert totals == {
        "cost": 0.004,
        "embedded": 0,
        "warnings": ["embedding skipped (KeyError)"],
    }
    assert conn.rolled_back == 1


def test_embed_step_warns_and_continues_when_the_api_fails(monkeypatch, capsys):
    def run_embed(conn, embedder):
        embedder.embed_documents(["x"])

    monkeypatch.setattr(daily.embed, "make_embedder", lambda alias: BrokenEmbedder())
    monkeypatch.setattr(daily.embed, "run_embed", run_embed)
    totals = {}
    daily._embed(RecordingConn(), totals)
    assert "warning: embedding skipped (RuntimeError: API down)" in capsys.readouterr().out
    assert totals["embedded"] == 0


def test_embed_step_reports_the_count_and_adds_the_cost(monkeypatch, capsys):
    seen = {}

    def run_embed(conn, embedder):
        seen["embedder"] = embedder
        return daily.embed.EmbedSummary("mistral-embed", 6000, 7, 3, 1200, 0.0012, 1.0)

    monkeypatch.setattr(daily.embed, "make_embedder", lambda alias: alias)
    monkeypatch.setattr(daily.embed, "run_embed", run_embed)
    totals = {"cost": 0.004}
    daily._embed(RecordingConn(), totals)
    assert seen["embedder"] == daily.embed.DEFAULT_MODEL == "mistral"
    assert totals["embedded"] == 7 and totals["cost"] == pytest.approx(0.0052)
    assert "embedded 7" in capsys.readouterr().out


def test_a_failing_embedder_does_not_fail_the_daily_run(monkeypatch, capsys):
    calls = []
    fake_steps(monkeypatch, calls)
    monkeypatch.setattr(daily, "_embed", REAL_EMBED_STEP)  # the real step; the others are fake
    monkeypatch.setattr(daily.embed, "make_embedder", lambda alias: BrokenEmbedder())
    monkeypatch.setattr(daily.embed, "run_embed", lambda c, e: e.embed_documents(["x"]))
    assert daily.run_daily() == 0
    out = capsys.readouterr().out
    assert "warning: embedding skipped" in out and "0 embedded" in out


class CountingEmbedder:
    """Stands in for an embedder that has served calls, some of them through the backup."""

    alias, model = "mistral", "mistral-embed"

    def __init__(self, backup_calls, calls):
        self.backup_calls, self.calls = backup_calls, calls


def _summary():
    return daily.embed.EmbedSummary("mistral-embed", 6000, 7, 3, 1200, 0.0012, 1.0)


@pytest.mark.parametrize("backup_calls", [0, 7])
def test_embed_step_reports_the_backup_only_when_it_served_calls(monkeypatch, capsys, backup_calls):
    embedder = CountingEmbedder(backup_calls, 12)
    monkeypatch.setattr(daily.embed, "make_embedder", lambda alias: embedder)
    monkeypatch.setattr(daily.embed, "run_embed", lambda conn, e: _summary())
    daily._embed(RecordingConn(), {"cost": 0.0})
    out = capsys.readouterr().out
    assert "embedded 7" in out
    if backup_calls:
        assert daily.embed.backup_line(embedder) in out
    else:
        assert "OpenRouter" not in out


@pytest.mark.parametrize("backup_calls", [0, 7])
def test_embed_command_reports_the_backup_only_when_it_served_calls(
    monkeypatch, capsys, backup_calls
):
    embedder = CountingEmbedder(backup_calls, 12)
    monkeypatch.setattr(cli.db, "connect", lambda: FakeConn())
    monkeypatch.setattr(cli.embed, "make_embedder", lambda alias: embedder)
    monkeypatch.setattr(cli.embed, "run_embed", lambda conn, e, **kw: _summary())
    monkeypatch.setattr(cli.embed, "pool_size", lambda conn: 10)
    assert cli.main(["embed", "--model", "mistral"]) == 0
    out = capsys.readouterr().out
    assert "embedded 7" in out
    if backup_calls:
        assert cli.embed.backup_line(embedder) in out
    else:
        assert "OpenRouter" not in out


# ---------- the scout step ----------


def test_scout_step_is_off_without_the_variable(monkeypatch, capsys):
    monkeypatch.delenv("JOBFACTS_SCOUT_PROFILE", raising=False)
    conn = RecordingConn()
    totals = {}
    daily._scout(conn, totals)
    assert "scout: off (JOBFACTS_SCOUT_PROFILE is not set)" in capsys.readouterr().out
    assert totals == {} and conn.rolled_back == 0


def test_scout_step_runs_and_reports(monkeypatch, capsys, tmp_path):
    from jobfacts.scout import providers, run
    from jobfacts.scout.run import Summary

    path = tmp_path / "profile.toml"
    path.write_text('summary = "Invented candidate."', encoding="utf-8")
    monkeypatch.setenv("JOBFACTS_SCOUT_PROFILE", str(path))
    provider = next(p for p in providers.PROVIDERS if p.name == "deepseek")
    monkeypatch.setattr(providers, "from_env", lambda: (provider, "model-x", object()))
    seen = {}

    def fake_run(conn, profile, triager, provider_name, limit=None):
        seen.update(summary=profile.summary, model=triager.model, params=triager.params)
        seen["provider"] = provider_name
        return Summary(1, 3, 2, 1, 100, 50, {"strong": 2})

    monkeypatch.setattr(run, "run_scout", fake_run)
    totals = {}
    daily._scout(RecordingConn(), totals)
    out = capsys.readouterr().out
    assert "provider: deepseek, model: model-x" in out
    assert "scout: 3 candidates, 2 verdicts (2 strong), 1 error, 150 tokens" in out
    assert "warning: scout: 1 of 3 postings failed" in out
    assert totals == {"scout": 2, "warnings": ["scout: 1 of 3 postings failed"]}
    assert seen["provider"] == "deepseek" and seen["params"] == provider.params


def scout_with_summary(monkeypatch, tmp_path, summary):
    """Run the real scout step with run_scout replaced by one that returns `summary`."""
    from jobfacts.scout import providers, run

    path = tmp_path / "profile.toml"
    path.write_text('summary = "Invented candidate."', encoding="utf-8")
    monkeypatch.setenv("JOBFACTS_SCOUT_PROFILE", str(path))
    deepseek = next(p for p in providers.PROVIDERS if p.name == "deepseek")
    monkeypatch.setattr(providers, "from_env", lambda: (deepseek, "m", object()))
    monkeypatch.setattr(run, "run_scout", lambda *a, **k: summary)


def test_a_provider_that_fails_every_posting_is_a_warning_not_a_failure(
    monkeypatch, capsys, tmp_path
):
    from jobfacts.scout.run import ERRORS_NOTE, Summary

    calls = []
    fake_steps(monkeypatch, calls)
    monkeypatch.setattr(daily, "_scout", REAL_SCOUT_STEP)
    scout_with_summary(monkeypatch, tmp_path, Summary(1, candidates=20, errors=3, note=ERRORS_NOTE))
    recorded = {}
    monkeypatch.setattr(monitor, "finish_run", lambda c, r, totals, step: recorded.update(totals))
    assert daily.run_daily() == 0
    out = capsys.readouterr().out
    warning = "scout: 3 of 20 postings failed (stopped: 3 errors in a row)"
    assert f"warning: {warning}" in out
    assert "scout: 20 candidates, 0 verdicts, 3 errors" in out and "5 embedded" in out
    assert recorded["warnings"] == [warning] and recorded["scout"] == 0


def test_a_scout_run_without_errors_records_no_warning(monkeypatch, capsys, tmp_path):
    from jobfacts.scout.run import Summary

    scout_with_summary(monkeypatch, tmp_path, Summary(1, 4, 4, 0, 10, 5, {"possible": 4}))
    totals = {}
    daily._scout(RecordingConn(), totals)
    assert "warning" not in capsys.readouterr().out
    assert totals == {"scout": 4}


@pytest.mark.parametrize(
    ("setup", "shown"),
    [
        ("no_file", "ProfileError: cannot read the profile file"),
        ("no_key", "ProviderError: no chat provider"),
        ("crash", "RuntimeError)"),
    ],
)
def test_scout_step_never_fails_and_records_a_warning(monkeypatch, capsys, tmp_path, setup, shown):
    from jobfacts.scout import providers, run

    path = tmp_path / "profile.toml"
    path.write_text('summary = "Private text that must not be printed."', encoding="utf-8")
    monkeypatch.setenv("JOBFACTS_SCOUT_PROFILE", str(tmp_path / "missing.toml"))
    if setup != "no_file":
        monkeypatch.setenv("JOBFACTS_SCOUT_PROFILE", str(path))
        monkeypatch.setattr(providers, "load_dotenv", lambda: None)
        for name in ("ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv("JOBFACTS_SCOUT_PROVIDER", raising=False)
    if setup == "crash":
        monkeypatch.setenv("DEEPSEEK_API_KEY", "invented-key")

        def boom(*args, **kwargs):
            raise RuntimeError("secret detail")

        monkeypatch.setattr(run, "run_scout", boom)
    conn = RecordingConn()
    totals = {}
    daily._scout(conn, totals)
    out = capsys.readouterr().out
    assert f"warning: scout skipped ({shown}" in out
    assert "secret detail" not in out and "Private text" not in out and "invented-key" not in out
    name = shown.split(":")[0].rstrip(")")
    assert totals == {"warnings": [f"scout skipped ({name})"]}
    assert conn.rolled_back == 1


def test_a_failing_scout_does_not_fail_the_daily_run(monkeypatch, capsys, tmp_path):
    calls = []
    fake_steps(monkeypatch, calls)
    monkeypatch.setattr(daily, "_scout", REAL_SCOUT_STEP)
    monkeypatch.setenv("JOBFACTS_SCOUT_PROFILE", str(tmp_path / "missing.toml"))
    assert daily.run_daily() == 0
    out = capsys.readouterr().out
    assert "warning: scout skipped (ProfileError" in out and "5 embedded" in out
