import json
import logging
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from .filters import hard_gate, keyword_matches
from .prompts import EVALUATION_PROMPT, SYSTEM_PROMPT, TITLE_ONLY_EVALUATION_PROMPT

logger = logging.getLogger(__name__)

_MODEL = "claude-sonnet-4-5"


def _call_llm(system: str, user_msg: str, max_tokens: int = 1024) -> str | None:
    """Call Claude. Uses Anthropic API if ANTHROPIC_API_KEY is set, otherwise falls
    back to the `claude` CLI (already authenticated via Claude Code)."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            from anthropic import Anthropic
            client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
            response = client.messages.create(
                model=_MODEL,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user_msg}],
            )
            return response.content[0].text
        except Exception as exc:
            logger.warning("Anthropic API call failed: %s", exc)
            return None

    # No API key — use the claude CLI (Claude Code's managed auth)
    full_prompt = f"{system}\n\n---\n\n{user_msg}"
    try:
        result = subprocess.run(
            ["claude", "-p", full_prompt],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode == 0:
            return result.stdout.strip()
        logger.warning("claude CLI non-zero exit: %s", result.stderr[:200])
    except FileNotFoundError:
        logger.error("No LLM available: set ANTHROPIC_API_KEY or install the claude CLI")
    except subprocess.TimeoutExpired:
        logger.error("claude CLI timed out")
    return None


def _extract_json(text: str) -> str:
    """Pull the first complete JSON object out of a response, tolerating any surrounding prose."""
    text = text.strip()
    # Strip markdown fences if present
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        text = text.rsplit("```", 1)[0].strip()
    # Find first { ... last }
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text

# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class SeniorityRange(BaseModel):
    min: str
    max: str


class SalaryConfig(BaseModel):
    min_inr: int | None = None
    currency: str = "INR"


class Preferences(BaseModel):
    target_roles: list[str]
    locations: list[str]
    remote_ok: bool
    # If non-empty, remote jobs must be globally remote or name one of these
    # countries/regions; remote-only-elsewhere jobs (e.g. "Remote - USA") are
    # dropped. Empty list keeps the old behavior (any remote passes).
    remote_countries: list[str] = []
    seniority: SeniorityRange
    salary: SalaryConfig
    visa_sponsorship_needed: bool
    fit_score_threshold: int = 70
    non_negotiables: list[dict] = []
    excluded_industries: list[str] = []
    excluded_titles: list[str] = []
    tech_keywords: list[str] = []
    over_seniority_tokens: list[str] = [
        "staff engineer", "staff software", "principal engineer", "principal software",
        "distinguished engineer", "fellow", "director of", "vp", "vp,", "vice president",
        "head of engineering", "engineering manager", "em,", "cto",
    ]
    under_seniority_tokens: list[str] = [
        "junior", "jr", "entry level", "entry-level", "intern", "internship",
        "graduate engineer", "associate engineer",
    ]
    india_cities: list[str] = [
        "india", "hyderabad", "bangalore", "bengaluru", "delhi", "ncr",
        "gurugram", "gurgaon", "noida", "mumbai", "pune", "chennai",
    ]


class EvaluationResult(BaseModel):
    fit_score: int
    matched_requirements: list[str]
    missing_requirements: list[str]
    strengths_for_role: list[str]
    concerns: list[str]
    should_apply: bool
    reasoning: str


# ---------------------------------------------------------------------------
# Config loader
# ---------------------------------------------------------------------------

def load_preferences(path: Path) -> Preferences:
    return Preferences(**yaml.safe_load(path.read_text()))


# ---------------------------------------------------------------------------
# LLM evaluation
# ---------------------------------------------------------------------------


def _call_claude(
    resume: str,
    job_description: str,
    prefs: Preferences,
) -> EvaluationResult | None:
    user_msg = EVALUATION_PROMPT.format(
        resume=resume,
        job_description=job_description,
        fit_score_threshold=prefs.fit_score_threshold,
        seniority_min=prefs.seniority.min,
        seniority_max=prefs.seniority.max,
        locations=", ".join(prefs.locations),
        remote_ok=prefs.remote_ok,
    )
    for attempt in range(2):
        try:
            raw = _call_llm(SYSTEM_PROMPT, user_msg, max_tokens=1024)
            if raw is None:
                raise RuntimeError("LLM returned no output")
            return EvaluationResult(**json.loads(_extract_json(raw)))
        except (ValidationError, json.JSONDecodeError, KeyError, IndexError, RuntimeError) as exc:
            if attempt == 0:
                logger.warning("Evaluation parse failed (attempt 1), retrying: %s", exc)
            else:
                logger.error("Evaluation parse failed (attempt 2), skipping: %s", exc)
    return None


def _call_claude_title_only(
    resume: str,
    title: str,
    company: str,
    prefs: Preferences,
) -> EvaluationResult | None:
    user_msg = TITLE_ONLY_EVALUATION_PROMPT.format(
        resume=resume,
        title=title,
        company=company,
        fit_score_threshold=prefs.fit_score_threshold,
        seniority_min=prefs.seniority.min,
        seniority_max=prefs.seniority.max,
        locations=", ".join(prefs.locations),
        remote_ok=prefs.remote_ok,
    )
    for attempt in range(2):
        try:
            raw = _call_llm(SYSTEM_PROMPT, user_msg, max_tokens=1024)
            if raw is None:
                raise RuntimeError("LLM returned no output")
            return EvaluationResult(**json.loads(_extract_json(raw)))
        except (ValidationError, json.JSONDecodeError, KeyError, IndexError, RuntimeError) as exc:
            if attempt == 0:
                logger.warning("Title-only evaluation parse failed (attempt 1), retrying: %s", exc)
            else:
                logger.error("Title-only evaluation parse failed (attempt 2), skipping: %s", exc)
    return None


def evaluate_job(
    resume: str,
    job_description: str,
    prefs: Preferences,
) -> EvaluationResult:
    """Evaluate a single job. Raises RuntimeError if LLM parse fails twice."""
    result = _call_claude(resume, job_description, prefs)
    if result is None:
        raise RuntimeError("LLM evaluation failed after 2 attempts")
    return result


# ---------------------------------------------------------------------------
# Batch runner
# ---------------------------------------------------------------------------

def run_evaluation(
    prefs: Preferences,
    resume: str,
    companies: list[str] | None = None,
    days: int | None = None,
    locations: list[str] | None = None,
    job_id: str | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[int, int, int]:
    """Evaluate status=new jobs. Returns (evaluated, should_apply, skipped).

    ``should_stop`` is polled before each job so a caller can cancel cleanly.
    """
    from db import get_jobs_for_evaluation, update_job_evaluation

    jobs = get_jobs_for_evaluation(companies=companies, days=days, locations=locations, job_id=job_id)
    if not jobs:
        logger.info("No new jobs to evaluate")
        return 0, 0, 0

    evaluated = should_apply_count = skipped_count = 0

    for job in jobs:
        if should_stop and should_stop():
            logger.info("Evaluation cancelled")
            break
        passes, reason = hard_gate(job, prefs)
        if not passes:
            logger.info("Hard gate: %s — %s [%s]", job["company"], job["title"], reason)
            update_job_evaluation(
                job["id"],
                fit_score=None,  # not scored — gate rejected before LLM
                status="should_not_apply",
                evaluation_json=json.dumps({"hard_gate_reason": reason}),
                notes=f"hard gate: {reason}",
            )
            skipped_count += 1
            evaluated += 1
            continue

        if not keyword_matches(job.get("description"), prefs):
            reason = "no tech keywords found in description"
            logger.info("Keyword gate: %s — %s [%s]", job["company"], job["title"], reason)
            update_job_evaluation(
                job["id"],
                fit_score=None,
                status="should_not_apply",
                evaluation_json=json.dumps({"hard_gate_reason": reason}),
                notes=f"hard gate: {reason}",
            )
            skipped_count += 1
            evaluated += 1
            continue

        description = job.get("description") or ""
        if description:
            logger.info("Evaluating: %s — %s", job["company"], job["title"])
            result = _call_claude(resume, description, prefs)
        else:
            logger.info("Evaluating (title only, no JD): %s — %s", job["company"], job["title"])
            result = _call_claude_title_only(resume, job["title"], job["company"], prefs)

        if result is None:
            update_job_evaluation(
                job["id"],
                fit_score=None,
                status="error",
                evaluation_json=json.dumps({"error": "LLM parse failed after 2 attempts"}),
                notes="LLM evaluation failed",
            )
            evaluated += 1
            continue

        final_status = "should_apply" if result.should_apply else "should_not_apply"
        update_job_evaluation(
            job["id"],
            fit_score=result.fit_score,
            status=final_status,
            evaluation_json=result.model_dump_json(),
            notes=result.reasoning,
        )
        logger.info(
            "  score=%d should_apply=%s — %s",
            result.fit_score, result.should_apply, result.reasoning[:80],
        )

        if result.should_apply:
            should_apply_count += 1
        else:
            skipped_count += 1
        evaluated += 1

    return evaluated, should_apply_count, skipped_count
