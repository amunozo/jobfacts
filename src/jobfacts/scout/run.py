"""One scout run: gather, judge one posting at a time, store each verdict at once."""

from dataclasses import dataclass, field

from jobfacts.scout import store
from jobfacts.scout.gather import gather
from jobfacts.scout.triage import FITS, verdict_key

BUDGET_NOTE = "stopped: token budget reached"
# A provider that is down fails every posting, each after the client's own retries and
# timeouts; stop early instead of spending the whole run on it. The next run tries again.
MAX_ERRORS_IN_A_ROW = 3
ERRORS_NOTE = f"stopped: {MAX_ERRORS_IN_A_ROW} errors in a row"


@dataclass
class Summary:
    run_id: int
    candidates: int = 0
    triaged: int = 0
    errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    by_fit: dict[str, int] = field(default_factory=dict)
    note: str | None = None

    def line(self) -> str:
        fits = ", ".join(f"{self.by_fit[f]} {f}" for f in FITS if self.by_fit.get(f))
        verdicts = f"{self.triaged} verdicts" + (f" ({fits})" if fits else "")
        errors = f"{self.errors} error" + ("" if self.errors == 1 else "s")
        tokens = self.input_tokens + self.output_tokens
        line = f"scout: {self.candidates} candidates, {verdicts}, {errors}, {tokens:,} tokens"
        return f"{line} ({self.note})" if self.note else line


def run_scout(conn, profile, triager, provider_name: str, limit: int | None = None) -> Summary:
    """Judge the gathered postings. A failed posting stores nothing, so a later run retries it;
    each verdict is committed on its own, so a crash loses at most one posting."""
    key = verdict_key(profile)
    run_id = store.start_run(conn, provider_name, triager.model)
    summary = Summary(run_id)
    status = "failed"
    errors_in_a_row = 0
    try:
        candidates = gather(conn, profile, key, limit)
        summary.candidates = len(candidates)
        for candidate in candidates:
            if summary.input_tokens + summary.output_tokens >= profile.max_tokens:
                summary.note = BUDGET_NOTE
                break
            verdict = triager.triage(profile, candidate)
            summary.input_tokens += verdict.input_tokens
            summary.output_tokens += verdict.output_tokens
            if verdict.error:
                summary.errors += 1
                errors_in_a_row += 1
                if errors_in_a_row >= MAX_ERRORS_IN_A_ROW:
                    summary.note = ERRORS_NOTE
                    break
                continue
            errors_in_a_row = 0
            store.save_item(conn, run_id, candidate, key, verdict)
            conn.commit()
            summary.triaged += 1
            summary.by_fit[verdict.fit] = summary.by_fit.get(verdict.fit, 0) + 1
        status = "ok"
    finally:
        if status == "failed":
            conn.rollback()
        store.finish_run(
            conn,
            run_id,
            status=status,
            candidates=summary.candidates,
            triaged=summary.triaged,
            errors=summary.errors,
            input_tokens=summary.input_tokens,
            output_tokens=summary.output_tokens,
            note=summary.note,
        )
    return summary
