"""Tests for Phase 2 evaluation — hard gates and schema validation.
No live API calls; all LLM paths are tested via fixtures.
"""
import json

import pytest
from pydantic import ValidationError

from evaluator.evaluate import EvaluationResult, Preferences
from evaluator.filters import _location_passes, hard_gate

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

PREFS_DATA = {
    "target_roles": [
        "Software Engineer", "Software Developer",
        "Backend Engineer", "Backend Developer",
        "Frontend Engineer", "Frontend Developer",
        "Full Stack Engineer", "Full Stack Developer",
        "Platform Engineer", "Infrastructure Engineer",
        "Site Reliability Engineer", "DevOps Engineer", "Cloud Engineer",
        "ML Engineer", "Machine Learning Engineer", "AI Engineer",
        "Data Engineer", "Mobile Engineer", "iOS Engineer", "Android Engineer",
        "Python Engineer", "Python Developer",
        "Java Engineer", "Java Developer",
        "JavaScript Developer", "TypeScript Engineer", "Node Developer",
        "Software Development Engineer", "Member of Technical Staff",
    ],
    "locations": [
        "Hyderabad, India", "Bangalore/Bengaluru, India", "New Delhi, India",
        "India", "Remote",
    ],
    "remote_ok": True,
    "seniority": {"min": "mid", "max": "Senior"},
    "salary": {"min_inr": 200000, "currency": "INR"},
    "visa_sponsorship_needed": False,
    "fit_score_threshold": 70,
    "non_negotiables": [],
    "excluded_industries": [],
    "excluded_titles": ["QA Engineer", "Test Engineer", "Data Center Engineer"],
}


@pytest.fixture
def prefs() -> Preferences:
    return Preferences(**PREFS_DATA)


def make_job(**overrides) -> dict:
    base = {
        "id": "abc123",
        "company": "Acme",
        "title": "Software Engineer",
        "url": "https://example.com/job/1",
        "apply_url": None,
        "ats": "greenhouse",
        "description": None,
        "location": "Hyderabad, India",
        "remote": False,
        "posted_at": None,
    }
    return {**base, **overrides}


# ---------------------------------------------------------------------------
# Hard gate — excluded titles
# ---------------------------------------------------------------------------

def test_excluded_title_qa(prefs):
    passes, reason = hard_gate(make_job(title="QA Engineer"), prefs)
    assert not passes
    assert "excluded title" in reason


def test_excluded_title_test_engineer(prefs):
    passes, reason = hard_gate(make_job(title="Senior Test Engineer"), prefs)
    assert not passes
    assert "excluded title" in reason


def test_excluded_title_case_insensitive(prefs):
    passes, reason = hard_gate(make_job(title="qa engineer"), prefs)
    assert not passes


# ---------------------------------------------------------------------------
# Hard gate — seniority too high
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Staff Software Engineer",
    "Staff Engineer",
    "Principal Engineer",
    "Principal Software Engineer",
    "Director of Engineering",
    "VP Engineering",
    "VP, Engineering",
    "Vice President of Engineering",
])
def test_over_seniority(prefs, title):
    passes, reason = hard_gate(make_job(title=title), prefs)
    assert not passes, f"Expected rejection for: {title}"
    assert "seniority too high" in reason


# ---------------------------------------------------------------------------
# Hard gate — seniority too low
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Junior Software Engineer",
    "Jr. Software Engineer",
    "Entry Level Software Engineer",
    "Entry-Level Backend Engineer",
    "Software Engineering Intern",
])
def test_under_seniority(prefs, title):
    passes, reason = hard_gate(make_job(title=title), prefs)
    assert not passes, f"Expected rejection for: {title}"
    assert "seniority too low" in reason


# ---------------------------------------------------------------------------
# Hard gate — location
# ---------------------------------------------------------------------------

def test_location_mismatch_uk(prefs):
    passes, reason = hard_gate(make_job(location="London, UK", remote=False), prefs)
    assert not passes
    assert "location mismatch" in reason


def test_location_mismatch_us(prefs):
    passes, reason = hard_gate(make_job(location="San Francisco, CA", remote=False), prefs)
    assert not passes


def test_location_passes_hyderabad(prefs):
    passes, _ = hard_gate(make_job(location="Hyderabad, Telangana"), prefs)
    assert passes


def test_location_passes_bangalore(prefs):
    passes, _ = hard_gate(make_job(location="Bangalore, Karnataka"), prefs)
    assert passes


def test_location_passes_bengaluru(prefs):
    passes, _ = hard_gate(make_job(location="Bengaluru"), prefs)
    assert passes


def test_location_passes_gurugram(prefs):
    passes, _ = hard_gate(make_job(location="Gurugram, Haryana"), prefs)
    assert passes


def test_location_passes_remote_flag(prefs):
    passes, _ = hard_gate(make_job(location="Anywhere", remote=True), prefs)
    assert passes


def test_location_passes_unknown(prefs):
    passes, _ = hard_gate(make_job(location=None, remote=None), prefs)
    assert passes


# ---------------------------------------------------------------------------
# Hard gate — remote_countries (remote jobs restricted by country)
# ---------------------------------------------------------------------------

@pytest.fixture
def prefs_india_remote() -> Preferences:
    return Preferences(**{**PREFS_DATA, "remote_countries": ["India", "APAC"]})


@pytest.mark.parametrize("location", [
    "Remote - USA",
    "Remote - UK",
    "Remote - Canada",
    "Remote - Singapore",
    "Remote - Poland",
])
def test_remote_only_elsewhere_fails(prefs_india_remote, location):
    passes, reason = hard_gate(make_job(location=location, remote=True), prefs_india_remote)
    assert not passes
    assert "location mismatch" in reason


@pytest.mark.parametrize("location", [
    "Remote - India",
    "Remote, Bengaluru",
    "Remote - APAC",
    "Remote",
    "Remote - Worldwide",
    "Remote (Anywhere)",
    "Hybrid - Bangalore, India",
])
def test_remote_india_or_global_passes(prefs_india_remote, location):
    passes, _ = hard_gate(make_job(location=location, remote=True), prefs_india_remote)
    assert passes


def test_remote_multi_location_including_india_passes(prefs_india_remote):
    job = make_job(location="Remote - USA; Remote - India", remote=True)
    passes, _ = hard_gate(job, prefs_india_remote)
    assert passes


@pytest.mark.parametrize("location", ["Remote - Canada", "Remote - USA", "Remote-Friendly, San Francisco, CA"])
def test_remote_text_without_remote_flag_still_gated(prefs_india_remote, location):
    """A bare 'Remote' in prefs.locations must not rescue a non-India job whose
    remote flag wasn't set by the scraper but whose location text says remote."""
    passes, reason = hard_gate(make_job(location=location, remote=False), prefs_india_remote)
    assert not passes
    assert "location mismatch" in reason


@pytest.mark.parametrize("location", [
    "Indiana, USA, Remote",
    "Indianapolis, Indiana",
    "Remote - Indiana",
])
def test_indiana_is_not_india(prefs_india_remote, location):
    for remote in (True, False):
        passes, _ = hard_gate(make_job(location=location, remote=remote), prefs_india_remote)
        assert not passes


def test_remote_text_without_flag_india_passes(prefs_india_remote):
    passes, _ = hard_gate(make_job(location="Remote - India", remote=False), prefs_india_remote)
    assert passes


@pytest.mark.parametrize("location", ["New York, NY", "London, UK", "Toronto, Canada", "Singapore"])
def test_inperson_outside_india_fails(prefs_india_remote, location):
    passes, reason = hard_gate(make_job(location=location, remote=False), prefs_india_remote)
    assert not passes
    assert "location mismatch" in reason


def test_remote_countries_empty_keeps_old_behavior(prefs):
    # prefs has remote_countries=[] (default) — any remote job passes
    passes, _ = hard_gate(make_job(location="Remote - USA", remote=True), prefs)
    assert passes


def test_nonremote_india_unaffected(prefs_india_remote):
    passes, _ = hard_gate(make_job(location="Hyderabad, Telangana", remote=False), prefs_india_remote)
    assert passes


# ---------------------------------------------------------------------------
# Hard gate — good jobs pass through
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Software Engineer",
    "Senior Software Engineer",
    "Backend Engineer",
    "Full Stack Engineer",
    "Software Engineer 2",
    "Software Engineer II",
    "Associate Software Engineer",
    "Python Engineer",
    "Python Developer",
    "Platform Engineer",
    "DevOps Engineer",
    "ML Engineer",
    "Data Engineer",
    "Software Development Engineer",
])
def test_good_title_passes(prefs, title):
    passes, reason = hard_gate(make_job(title=title), prefs)
    assert passes, f"Expected pass for '{title}', got: {reason}"


# ---------------------------------------------------------------------------
# Hard gate — irrelevant roles rejected by role-relevance check
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Finance & Strategy, GTM",
    "Account Executive",
    "Marketing Manager",
    "Security Engineer",
    # "Data Center Engineer" is intentionally absent: token matching treats
    # {"data","engineer"} ⊆ {"data","center","engineer"} as a hit for "Data Engineer".
    # Exclude it via excluded_titles in preferences instead (done in PREFS_DATA above).
    "Sales Development Representative",
    "Product Operations Manager",
    "Recruiter",
    "Legal Counsel",
    "Business Analyst",
])
def test_irrelevant_title_rejected(prefs, title):
    passes, reason = hard_gate(make_job(title=title), prefs)
    assert not passes, f"Expected rejection for '{title}'"
    assert "not relevant" in reason


# ---------------------------------------------------------------------------
# EvaluationResult schema
# ---------------------------------------------------------------------------

VALID_EVAL = {
    "fit_score": 82,
    "matched_requirements": ["Java", "Spring Boot", "AWS"],
    "missing_requirements": ["Kubernetes"],
    "strengths_for_role": ["6 years Java", "Snowflake/Spark experience"],
    "concerns": ["No K8s experience mentioned"],
    "should_apply": True,
    "reasoning": "Strong backend match with relevant fintech pipeline experience.",
}


def test_evaluation_result_valid():
    result = EvaluationResult(**VALID_EVAL)
    assert result.fit_score == 82
    assert result.should_apply is True
    assert len(result.matched_requirements) == 3


def test_evaluation_result_roundtrip_json():
    result = EvaluationResult(**VALID_EVAL)
    restored = EvaluationResult(**json.loads(result.model_dump_json()))
    assert restored == result


def test_evaluation_result_rejects_bad_fit_score():
    with pytest.raises(ValidationError):
        EvaluationResult(**{**VALID_EVAL, "fit_score": "not-a-number"})


def test_evaluation_result_rejects_missing_field():
    data = {k: v for k, v in VALID_EVAL.items() if k != "reasoning"}
    with pytest.raises(ValidationError):
        EvaluationResult(**data)


# ---------------------------------------------------------------------------
# Preferences schema
# ---------------------------------------------------------------------------

def test_preferences_loads():
    prefs = Preferences(**PREFS_DATA)
    assert prefs.fit_score_threshold == 70
    assert prefs.seniority.min == "mid"
    assert "India" in prefs.locations


def test_preferences_defaults():
    minimal = {**PREFS_DATA}
    del minimal["fit_score_threshold"]
    prefs = Preferences(**minimal)
    assert prefs.fit_score_threshold == 70


def test_evaluation_passes_schema_and_parses(monkeypatch):
    """The LLM call gets the EvaluationResult JSON schema; its JSON output is validated."""
    from evaluator import evaluate

    seen = {}

    def fake_llm(system, user_msg, max_tokens=1024, json_schema=None):
        seen["schema"] = json_schema
        return json.dumps({
            "fit_score": 80, "matched_requirements": [], "missing_requirements": [],
            "strengths_for_role": [], "concerns": [], "should_apply": True, "reasoning": "ok",
        })

    monkeypatch.setattr(evaluate, "_call_llm", fake_llm)
    prefs = Preferences(
        target_roles=["Engineer"], locations=["India"], remote_ok=True,
        seniority={"min": "mid", "max": "senior"}, salary={}, visa_sponsorship_needed=False,
    )
    result = evaluate._call_claude("resume", "jd", prefs)
    assert result is not None and result.fit_score == 80
    assert seen["schema"] == EvaluationResult.model_json_schema()


def test_run_evaluation_records_eval_mode(tmp_path, monkeypatch):
    """Jobs with a description are marked 'jd'; jobs without are 'title_only'."""
    import sqlite3
    from unittest.mock import patch

    from evaluator import evaluate

    result = EvaluationResult(
        fit_score=60, matched_requirements=[], missing_requirements=[],
        strengths_for_role=[], concerns=[], should_apply=False, reasoning="r",
    )
    monkeypatch.setattr(evaluate, "hard_gate", lambda job, prefs: (True, ""))
    monkeypatch.setattr(evaluate, "keyword_matches", lambda desc, prefs: True)
    monkeypatch.setattr(evaluate, "_call_claude", lambda *a, **k: result)
    monkeypatch.setattr(evaluate, "_call_claude_title_only", lambda *a, **k: result)

    prefs = Preferences(
        target_roles=["Engineer"], locations=["India"], remote_ok=True,
        seniority={"min": "mid", "max": "senior"}, salary={}, visa_sponsorship_needed=False,
    )
    db_path = tmp_path / "jobs.sqlite"
    with patch("db.DB_PATH", db_path):
        from db import init_db, upsert_job
        init_db()
        for job_id, desc in (("with_jd", "Build services in Java."), ("no_jd", None)):
            upsert_job({
                "id": job_id, "company": "Acme", "title": "Engineer", "url": f"https://x/{job_id}",
                "apply_url": None, "ats": "oracle", "description": desc, "location": "",
                "remote": None, "posted_at": None,
            })
        evaluate.run_evaluation(prefs, "resume")

    conn = sqlite3.connect(db_path)
    modes = dict(conn.execute("SELECT id, eval_mode FROM jobs"))
    conn.close()
    assert modes == {"with_jd": "jd", "no_jd": "title_only"}
