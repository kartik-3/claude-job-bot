"""Callable pipeline operations shared by the CLI (main.py) and the dashboard API.

Nothing here prints, prompts for input, or calls sys.exit. Problems the caller
can fix (missing profile files, bad arguments) raise PipelineError. Long-running
operations accept an optional ``should_stop`` callback that is polled between
units of work so the dashboard can cancel them cooperatively.
"""

import csv
import io
import json
import logging
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

logger = logging.getLogger(__name__)

StopCheck = Callable[[], bool]

PREFS_PATH = Path("profile/preferences.yaml")
RESUME_PATH = Path("profile/resume.md")
FIELD_ANSWERS_PATH = Path("profile/field_answers.yaml")
COVER_LETTER_TEMPLATE_PATH = Path("profile_templates/cover_letter_template.md")
SOURCES_PATH = Path("sources.yaml")
OUTPUTS_DIR = Path("outputs")

REPORT_FIELDS = ["score", "eval_mode", "status", "company", "title", "url", "notes"]


class PipelineError(Exception):
    """A user-fixable problem (missing file, bad argument). Message is safe to show."""


class DiscoverResult(BaseModel):
    new: int = 0
    filtered: int = 0
    retro_filtered: int = 0
    filtering_enabled: bool = False
    cancelled: bool = False

    def summary(self) -> str:
        text = f"Discovery complete — {self.new} new jobs added"
        if self.filtering_enabled:
            text += f", {self.filtered} filtered by preferences"
            if self.retro_filtered:
                text += f" ({self.retro_filtered} retroactively from existing new jobs)"
        if self.cancelled:
            text += " (cancelled early)"
        return text


class EvaluateResult(BaseModel):
    evaluated: int
    should_apply: int
    skipped: int

    def summary(self) -> str:
        return (
            f"Evaluated {self.evaluated} jobs — "
            f"{self.should_apply} to apply, {self.skipped} skipped"
        )


class RegateResult(BaseModel):
    checked: int = 0
    failing: int = 0  # jobs in a re-gateable status that fail the current filters
    updated: int = 0  # rows actually changed (always 0 on a dry run)
    by_status: dict[str, int] = {}  # failing jobs, keyed by their status before the change
    left_alone: int = 0  # fail the filters but already progressed (tailored, applied, ...)
    apply: bool = False
    backup_path: str | None = None
    cancelled: bool = False

    def summary(self) -> str:
        parts = ", ".join(f"{n} {s}" for s, n in sorted(self.by_status.items())) or "none"
        text = f"{self.failing} of {self.checked} jobs fail the current filters ({parts})"
        if self.left_alone:
            text += f"; {self.left_alone} further job(s) already past evaluation were left alone"
        if self.apply:
            text += f". Marked {self.updated} should_not_apply; backup: {self.backup_path}"
        elif self.failing:
            text += ". Dry run — nothing changed (run with --apply to mark them should_not_apply)"
        if self.cancelled:
            text += " (cancelled early)"
        return text


class TailorResult(BaseModel):
    tailored: int
    failed: int

    def summary(self) -> str:
        return f"Tailored {self.tailored} jobs — {self.failed} failed"


class ApplyResult(BaseModel):
    applied: int
    dry_run: int
    needs_manual: int
    live: bool

    def summary(self) -> str:
        mode = "LIVE" if self.live else "DRY RUN"
        return (
            f"[{mode}] Applied: {self.applied} | "
            f"Dry-run complete: {self.dry_run} | Needs manual: {self.needs_manual}"
        )


# ---------------------------------------------------------------------------
# Discover
# ---------------------------------------------------------------------------

_MAX_AGE_DAYS: dict[str, int] = {
    "workday": 30,  # Workday 30+ already filtered in scraper; this catches N-day strings
}
_DEFAULT_MAX_AGE_DAYS = 60


def _job_too_old(job: dict) -> bool:
    """Return True if posted_at is parseable and older than the ATS max age."""
    from datetime import date

    posted = job.get("posted_at")
    if not posted:
        return False
    try:
        posted_date = date.fromisoformat(str(posted)[:10])
    except ValueError:
        return False
    max_age = _MAX_AGE_DAYS.get(job.get("ats", ""), _DEFAULT_MAX_AGE_DAYS)
    return (date.today() - posted_date).days > max_age


def _apply_filter(job: dict, prefs) -> tuple[bool, str]:
    """Run hard_gate + keyword_matches. Returns (passes, reason)."""
    from evaluator.filters import hard_gate, keyword_matches

    passes, reason = hard_gate(job, prefs)
    if not passes:
        return False, reason
    if not keyword_matches(job.get("description"), prefs):
        return False, "no tech keywords in description"
    return True, ""


def _fix_workday_urls(company_name: str, host: str, site: str) -> int:
    """Fix existing DB records that are missing /{site}/ in their Workday URL.
    Returns the number of rows updated."""
    from db import get_connection
    from scrapers.base import make_job_id

    broken_prefix = f"https://{host}/job/"
    correct_prefix = f"https://{host}/{site}/job/"

    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, company, title, url FROM jobs WHERE ats='workday' AND company=? AND url LIKE ?",
            (company_name, f"https://{host}/job/%"),
        ).fetchall()
        for row in rows:
            new_url = row["url"].replace(broken_prefix, correct_prefix, 1)
            new_id = make_job_id(row["company"], row["title"], new_url)
            conn.execute(
                "UPDATE jobs SET id=?, url=?, apply_url=? WHERE id=?",
                (new_id, new_url, new_url, row["id"]),
            )
    return len(rows)


def run_discover(
    companies: list[str] | None = None,
    should_stop: StopCheck | None = None,
) -> DiscoverResult:
    """Scrape ATS sources into the DB. ``companies`` are case-insensitive name substrings."""
    import yaml

    from db import get_jobs_by_status, init_db, update_job_evaluation, upsert_job
    from evaluator.evaluate import load_preferences
    from scrapers import get_scraper
    from scrapers.base import Company

    init_db()

    prefs = None
    if PREFS_PATH.exists():
        prefs = load_preferences(PREFS_PATH)
        logger.info(
            "Preferences loaded — %d target roles, locations: %s, remote_ok: %s",
            len(prefs.target_roles),
            prefs.locations,
            prefs.remote_ok,
        )
    else:
        logger.warning("%s not found — storing all jobs without filtering", PREFS_PATH)

    if not SOURCES_PATH.exists():
        raise PipelineError(f"Missing {SOURCES_PATH}")
    source_companies = [Company(**c) for c in yaml.safe_load(SOURCES_PATH.read_text())]

    if companies:
        filters = [f.strip().lower() for f in companies if f.strip()]
        source_companies = [
            c for c in source_companies if any(f in c.name.lower() for f in filters)
        ]
        logger.info(
            "Filtered to %d companies: %s",
            len(source_companies), [c.name for c in source_companies],
        )

    result = DiscoverResult(filtering_enabled=prefs is not None)

    for company in source_companies:
        if should_stop and should_stop():
            result.cancelled = True
            logger.info("Discovery cancelled")
            break

        scraper = get_scraper(company.ats)
        if scraper is None:
            logger.warning("No scraper for ATS '%s' (company: %s) — skipping", company.ats, company.name)
            continue
        try:
            jobs = scraper.fetch_jobs(company)
        except Exception as exc:
            logger.error("Failed to fetch jobs for %s: %s", company.name, exc)
            continue

        kept = filtered = 0
        for job in jobs:
            job_dict = job.model_dump()
            if _job_too_old(job_dict):
                logger.info("  skip  %s — %s [too old: %s]", company.name, job.title, job.posted_at)
                filtered += 1
                continue
            if prefs is not None:
                passes, reason = _apply_filter(job_dict, prefs)
                if not passes:
                    logger.info("  skip  %s — %s [%s]", company.name, job.title, reason)
                    filtered += 1
                    continue
            if upsert_job(job_dict):
                kept += 1

        result.new += kept
        result.filtered += filtered
        logger.info("%s: %d fetched, %d new, %d filtered", company.name, len(jobs), kept, filtered)

        # One-time URL fix for Workday jobs stored before the /{site}/ bug was fixed.
        if company.ats == "workday" and company.slug and "/" in company.slug:
            host_part, site = company.slug.split("/", 1)
            fixed = _fix_workday_urls(company.name, f"{host_part}.myworkdayjobs.com", site)
            if fixed:
                logger.info("%s: fixed %d broken Workday URLs", company.name, fixed)

    # Retroactively filter any status=new jobs already in the DB that no longer
    # match preferences (e.g. after preferences were tightened).
    if prefs is not None and not result.cancelled:
        for job in get_jobs_by_status("new"):
            passes, reason = _apply_filter(job, prefs)
            if not passes:
                logger.info("  retro-filter  %s — %s [%s]", job["company"], job["title"], reason)
                update_job_evaluation(
                    job["id"],
                    fit_score=0,
                    status="should_not_apply",
                    evaluation_json=json.dumps({"hard_gate_reason": reason}),
                    notes=f"filtered at discover: {reason}",
                )
                result.retro_filtered += 1

    result.filtered += result.retro_filtered
    return result


# Statuses whose location/seniority verdict can be re-decided. Jobs further along
# (tailored, applied, referral stages, needs_manual, ...) reflect your own progress.
REGATE_STATUSES = ("new", "evaluated", "should_apply", "should_not_apply", "error")
_GATED_NOTE_PREFIXES = ("hard gate:", "filtered at discover:")


def _already_gated(job: dict) -> bool:
    """True for rows a previous gate pass already rejected, so re-running is a no-op."""
    return job["status"] == "should_not_apply" and (job.get("notes") or "").startswith(
        _GATED_NOTE_PREFIXES
    )


def run_regate(apply: bool = False, should_stop: StopCheck | None = None) -> RegateResult:
    """Re-apply the current hard filters to jobs already in the DB.

    Dry run by default. With ``apply=True`` the DB is backed up first, then every
    job in REGATE_STATUSES that fails the gate becomes should_not_apply with the
    reason in notes — the same shape evaluate gives gate rejections.
    """
    from db import backup_db, get_connection, init_db, update_job_evaluation
    from evaluator.evaluate import load_preferences

    init_db()
    preflight_regate()
    prefs = load_preferences(PREFS_PATH)

    with get_connection() as conn:
        jobs = [dict(r) for r in conn.execute("SELECT * FROM jobs")]

    result = RegateResult(apply=apply, checked=len(jobs))
    to_change: list[tuple[dict, str]] = []
    for job in jobs:
        if should_stop and should_stop():
            result.cancelled = True
            return result
        passes, reason = _apply_filter(job, prefs)
        if passes:
            continue
        if job["status"] not in REGATE_STATUSES:
            result.left_alone += 1
            continue
        if _already_gated(job):
            continue
        to_change.append((job, reason))
        result.by_status[job["status"]] = result.by_status.get(job["status"], 0) + 1

    result.failing = len(to_change)
    for job, reason in to_change:
        logger.info("  regate  %s — %s [%s]", job["company"], job["title"], reason)

    if apply and to_change:
        result.backup_path = str(backup_db())
        logger.info("Backed up database to %s", result.backup_path)
        for job, reason in to_change:
            if should_stop and should_stop():
                result.cancelled = True
                break
            update_job_evaluation(
                job["id"],
                fit_score=None,
                status="should_not_apply",
                evaluation_json=json.dumps({"hard_gate_reason": reason}),
                notes=f"hard gate: {reason}",
            )
            result.updated += 1
    return result


# ---------------------------------------------------------------------------
# Evaluate / tailor / apply
# ---------------------------------------------------------------------------

def _require(path: Path, template_hint: str) -> None:
    if not path.exists():
        raise PipelineError(f"Missing {path} — copy from {template_hint}")


def preflight_regate() -> None:
    _require(PREFS_PATH, "profile_templates/preferences.example.yaml")


def preflight_evaluate() -> None:
    _require(PREFS_PATH, "profile_templates/preferences.yaml")
    _require(RESUME_PATH, "profile_templates/resume.md")


def preflight_tailor() -> None:
    _require(RESUME_PATH, "profile_templates/resume.md")
    _require(COVER_LETTER_TEMPLATE_PATH, "the repo (profile_templates/)")


def preflight_apply() -> None:
    _require(FIELD_ANSWERS_PATH, "profile_templates/field_answers.yaml")


def run_evaluate(
    companies: list[str] | None = None,
    days: int | None = None,
    locations: list[str] | None = None,
    job_id: str | None = None,
    should_stop: StopCheck | None = None,
) -> EvaluateResult:
    from db import init_db
    from evaluator.evaluate import load_preferences, run_evaluation

    init_db()
    preflight_evaluate()
    prefs = load_preferences(PREFS_PATH)
    resume = RESUME_PATH.read_text()

    evaluated, should_apply, skipped = run_evaluation(
        prefs, resume,
        companies=companies, days=days, locations=locations, job_id=job_id,
        should_stop=should_stop,
    )
    return EvaluateResult(evaluated=evaluated, should_apply=should_apply, skipped=skipped)


def run_tailor(
    review: bool = False,
    should_stop: StopCheck | None = None,
) -> TailorResult:
    from db import init_db
    from tailor.tailor import run_tailoring

    init_db()
    preflight_tailor()
    resume_md = RESUME_PATH.read_text()
    template_md = COVER_LETTER_TEMPLATE_PATH.read_text()

    tailored, failed = run_tailoring(
        resume_md, template_md, OUTPUTS_DIR, review=review, should_stop=should_stop
    )
    return TailorResult(tailored=tailored, failed=failed)


def run_apply_pipeline(
    ats: str | None = None,
    dry_run: bool = True,
    should_stop: StopCheck | None = None,
) -> ApplyResult:
    """Apply to tailored jobs. Dry-run unless ``dry_run=False``.

    This function has no confirmation of its own: the CLI prompts, and the API
    requires an explicit confirm token before passing dry_run=False.
    """
    from applier import run_apply
    from db import init_db

    init_db()
    preflight_apply()

    applied, dry_run_count, manual = run_apply(
        field_answers_path=FIELD_ANSWERS_PATH,
        outputs_dir=OUTPUTS_DIR,
        ats_filter=ats,
        dry_run=dry_run,
        should_stop=should_stop,
    )
    return ApplyResult(
        applied=applied, dry_run=dry_run_count, needs_manual=manual, live=not dry_run
    )


# ---------------------------------------------------------------------------
# Status / report / clear
# ---------------------------------------------------------------------------

def status_summary(include_companies: bool = False) -> dict:
    """Counts per status (non-zero only, in STATUSES order) plus optional company stats."""
    from db import STATUSES, count_jobs, get_company_stats, init_db

    init_db()
    total = count_jobs()
    by_status = {s: n for s in STATUSES if (n := count_jobs(s))} if total else {}
    summary: dict = {"total": total, "by_status": by_status}
    if include_companies:
        summary["companies"] = get_company_stats()
    return summary


def report_rows(status: str | None = None) -> list[dict]:
    """Evaluated jobs shaped as REPORT_FIELDS, ranked by fit score."""
    from db import STATUSES, get_evaluated_jobs, init_db

    if status and status not in STATUSES:
        raise PipelineError(f"Invalid status: {status}")
    init_db()
    return [
        {
            "score": job["fit_score"] if job["fit_score"] is not None else "",
            "eval_mode": job["eval_mode"] or "",
            "status": job["status"] or "",
            "company": job["company"] or "",
            "title": job["title"] or "",
            "url": job["apply_url"] or job["url"] or "",
            "notes": job["notes"] or "",
        }
        for job in get_evaluated_jobs(status_filter=status or None)
    ]


def write_report_csv(rows: list[dict], fileobj: io.TextIOBase) -> None:
    writer = csv.DictWriter(fileobj, fieldnames=REPORT_FIELDS)
    writer.writeheader()
    writer.writerows(rows)


def clear_jobs() -> int:
    """Delete every job row. Returns how many were deleted. No confirmation here."""
    from db import count_jobs, get_connection, init_db

    init_db()
    total = count_jobs()
    if total:
        with get_connection() as conn:
            conn.execute("DELETE FROM jobs")
    return total
