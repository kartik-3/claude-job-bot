"""Tests for pipeline.py — discover (fixture scrapers), report, status, clear."""
import io
from pathlib import Path
from unittest.mock import patch

import pytest

import pipeline


@pytest.fixture
def tmp_db(tmp_path):
    with patch("db.DB_PATH", tmp_path / "jobs.sqlite"):
        from db import init_db
        init_db()
        yield


def _job(n: int, **overrides) -> dict:
    base = {
        "id": f"id{n}", "company": "Acme", "title": f"Engineer {n}",
        "url": f"https://example.com/{n}", "apply_url": f"https://example.com/{n}/apply",
        "ats": "greenhouse", "description": "python", "location": "Remote",
        "remote": True, "posted_at": None,
    }
    return {**base, **overrides}


class _FakeJob:
    def __init__(self, data: dict) -> None:
        self.data = data
        self.title = data["title"]
        self.posted_at = data["posted_at"]

    def model_dump(self) -> dict:
        return dict(self.data)


class _FakeScraper:
    def __init__(self, jobs: list[dict]) -> None:
        self._jobs = jobs

    def fetch_jobs(self, company) -> list[_FakeJob]:
        return [_FakeJob(j) for j in self._jobs]


def _write_sources(tmp_path: Path) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(
        "- {name: Acme, ats: greenhouse, slug: acme}\n"
        "- {name: Beta, ats: greenhouse, slug: beta}\n"
    )
    return path


class TestRunDiscover:
    def test_inserts_new_jobs_without_prefs(self, tmp_db, tmp_path):
        scraper = _FakeScraper([_job(1), _job(2)])
        with patch.object(pipeline, "SOURCES_PATH", _write_sources(tmp_path)), \
             patch.object(pipeline, "PREFS_PATH", tmp_path / "missing.yaml"), \
             patch("scrapers.get_scraper", return_value=scraper):
            result = pipeline.run_discover()
        # Both companies return the same ids, so the second is deduped.
        assert result.new == 2
        assert result.filtering_enabled is False
        assert "2 new jobs" in result.summary()

    def test_company_filter(self, tmp_db, tmp_path):
        calls: list[str] = []

        def get_scraper(ats):
            calls.append(ats)
            return _FakeScraper([_job(1)])

        with patch.object(pipeline, "SOURCES_PATH", _write_sources(tmp_path)), \
             patch.object(pipeline, "PREFS_PATH", tmp_path / "missing.yaml"), \
             patch("scrapers.get_scraper", side_effect=get_scraper):
            pipeline.run_discover(companies=["beta"])
        assert len(calls) == 1

    def test_scraper_failure_is_skipped(self, tmp_db, tmp_path):
        class Boom:
            def fetch_jobs(self, company):
                raise RuntimeError("network down")

        with patch.object(pipeline, "SOURCES_PATH", _write_sources(tmp_path)), \
             patch.object(pipeline, "PREFS_PATH", tmp_path / "missing.yaml"), \
             patch("scrapers.get_scraper", return_value=Boom()):
            result = pipeline.run_discover()
        assert result.new == 0

    def test_should_stop_cancels_before_first_company(self, tmp_db, tmp_path):
        with patch.object(pipeline, "SOURCES_PATH", _write_sources(tmp_path)), \
             patch.object(pipeline, "PREFS_PATH", tmp_path / "missing.yaml"), \
             patch("scrapers.get_scraper", return_value=_FakeScraper([_job(1)])):
            result = pipeline.run_discover(should_stop=lambda: True)
        assert result.cancelled is True
        assert result.new == 0

    def test_missing_sources_raises(self, tmp_db, tmp_path):
        with patch.object(pipeline, "SOURCES_PATH", tmp_path / "nope.yaml"), \
             patch.object(pipeline, "PREFS_PATH", tmp_path / "missing.yaml"):
            with pytest.raises(pipeline.PipelineError):
                pipeline.run_discover()


class TestPreflight:
    def test_evaluate_requires_profile_files(self, tmp_path):
        with patch.object(pipeline, "PREFS_PATH", tmp_path / "p.yaml"), \
             patch.object(pipeline, "RESUME_PATH", tmp_path / "r.md"):
            with pytest.raises(pipeline.PipelineError, match="Missing"):
                pipeline.preflight_evaluate()

    def test_apply_requires_field_answers(self, tmp_path):
        with patch.object(pipeline, "FIELD_ANSWERS_PATH", tmp_path / "fa.yaml"):
            with pytest.raises(pipeline.PipelineError, match="Missing"):
                pipeline.preflight_apply()


class TestStatusReportClear:
    def test_status_summary(self, tmp_db):
        from db import upsert_job
        upsert_job(_job(1))
        upsert_job(_job(2))
        summary = pipeline.status_summary(include_companies=True)
        assert summary["total"] == 2
        assert summary["by_status"] == {"new": 2}
        assert summary["companies"][0]["company"] == "Acme"

    def test_report_rows_and_csv(self, tmp_db):
        from db import update_job_evaluation, upsert_job
        upsert_job(_job(1))
        upsert_job(_job(2))
        update_job_evaluation("id1", 80, "should_apply", "{}", "good")
        rows = pipeline.report_rows()
        assert [r["status"] for r in rows] == ["should_apply"]  # 'new' excluded
        buf = io.StringIO()
        pipeline.write_report_csv(rows, buf)
        lines = buf.getvalue().strip().splitlines()
        assert lines[0].split(",") == pipeline.REPORT_FIELDS
        assert len(lines) == 2

    def test_report_rejects_bad_status(self, tmp_db):
        with pytest.raises(pipeline.PipelineError):
            pipeline.report_rows("bogus")

    def test_clear_jobs(self, tmp_db):
        from db import count_jobs, upsert_job
        upsert_job(_job(1))
        assert pipeline.clear_jobs() == 1
        assert count_jobs() == 0
        assert pipeline.clear_jobs() == 0
