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


class TestRegate:
    PREFS = (
        "target_roles: []\n"
        "locations: [India, Remote]\n"
        "remote_ok: true\n"
        "remote_countries: [India]\n"
        "seniority: {min: mid, max: senior}\n"
        "salary: {}\n"
        "visa_sponsorship_needed: false\n"
    )

    @pytest.fixture
    def seeded(self, tmp_db, tmp_path):
        import sqlite3

        from db import update_job_evaluation, upsert_job

        prefs = tmp_path / "preferences.yaml"
        prefs.write_text(self.PREFS)
        upsert_job(_job(1, location="Bengaluru, India", remote=False))   # passes, new
        upsert_job(_job(2, location="Toronto, Canada", remote=False))    # fails, new
        upsert_job(_job(3, location="Remote - Canada", remote=True))     # fails, evaluated
        upsert_job(_job(4, location="Toronto, Canada", remote=False))    # fails, but applied
        upsert_job(_job(5, location="Toronto, Canada", remote=False))    # already gated
        upsert_job(_job(6, location="Remote - USA", remote=True))        # fails, scored should_not_apply
        update_job_evaluation("id3", 85, "should_apply", "{}", notes="great fit")
        update_job_evaluation("id5", None, "should_not_apply", "{}", notes="hard gate: location mismatch: Toronto")
        update_job_evaluation("id6", 65, "should_not_apply", "{}", notes="meh")
        import db
        conn = sqlite3.connect(db.DB_PATH)
        conn.execute("UPDATE jobs SET status = 'applied' WHERE id = 'id4'")
        conn.commit()
        conn.close()
        with patch.object(pipeline, "PREFS_PATH", prefs):
            yield tmp_path

    def _rows(self):
        import sqlite3

        import db
        conn = sqlite3.connect(db.DB_PATH)
        conn.row_factory = sqlite3.Row
        rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM jobs")}
        conn.close()
        return rows

    def test_dry_run_changes_nothing(self, seeded):
        before = self._rows()
        result = pipeline.run_regate()
        assert result.apply is False and result.updated == 0 and result.backup_path is None
        assert result.failing == 3
        assert result.by_status == {"new": 1, "should_apply": 1, "should_not_apply": 1}
        assert result.left_alone == 1
        assert self._rows() == before
        assert "Dry run" in result.summary()

    def test_apply_marks_failing_jobs(self, seeded):
        result = pipeline.run_regate(apply=True)
        assert result.updated == 3
        rows = self._rows()
        for job_id in ("id2", "id3", "id6"):
            assert rows[job_id]["status"] == "should_not_apply"
            assert rows[job_id]["fit_score"] is None
            assert rows[job_id]["notes"].startswith("hard gate: location mismatch")
            assert rows[job_id]["eval_provider"] is None
        assert rows["id1"]["status"] == "new"        # passes the gate
        assert rows["id4"]["status"] == "applied"    # user progress is never touched
        assert rows["id5"]["notes"] == "hard gate: location mismatch: Toronto"

    def test_apply_writes_backup_with_original_data(self, seeded):
        import sqlite3

        result = pipeline.run_regate(apply=True)
        assert result.backup_path and Path(result.backup_path).exists()
        conn = sqlite3.connect(result.backup_path)
        row = conn.execute("SELECT status, fit_score FROM jobs WHERE id = 'id3'").fetchone()
        conn.close()
        assert row == ("should_apply", 85)

    def test_idempotent(self, seeded):
        pipeline.run_regate(apply=True)
        again = pipeline.run_regate(apply=True)
        assert again.failing == 0 and again.updated == 0 and again.backup_path is None

    def test_should_stop(self, seeded):
        result = pipeline.run_regate(apply=True, should_stop=lambda: True)
        assert result.cancelled is True and result.updated == 0

    def test_missing_preferences_raises(self, tmp_db, tmp_path):
        with patch.object(pipeline, "PREFS_PATH", tmp_path / "nope.yaml"):
            with pytest.raises(pipeline.PipelineError):
                pipeline.run_regate()
