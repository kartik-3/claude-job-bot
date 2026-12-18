"""Tests for DB layer — deduplication and upsert behaviour."""
import os
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture
def tmp_db(tmp_path):
    db_path = tmp_path / "jobs.sqlite"
    with patch("db.DB_PATH", db_path):
        from db import init_db
        init_db()
        yield db_path


def _sample_job(**overrides) -> dict:
    base = {
        "id": "abc123",
        "company": "Acme",
        "title": "Software Engineer",
        "url": "https://example.com/job/1",
        "apply_url": "https://example.com/job/1/apply",
        "ats": "greenhouse",
        "description": "A great job.",
        "location": "Remote",
        "remote": True,
        "posted_at": "2026-04-01T10:00:00Z",
    }
    return {**base, **overrides}


class TestUpsertDedupe:
    def test_first_insert_returns_true(self, tmp_db):
        with patch("db.DB_PATH", tmp_db):
            from db import upsert_job
            is_new = upsert_job(_sample_job())
        assert is_new is True

    def test_second_insert_returns_false(self, tmp_db):
        with patch("db.DB_PATH", tmp_db):
            from db import upsert_job
            upsert_job(_sample_job())
            is_new = upsert_job(_sample_job())
        assert is_new is False

    def test_no_duplicate_rows_after_two_upserts(self, tmp_db):
        with patch("db.DB_PATH", tmp_db):
            from db import count_jobs, upsert_job
            upsert_job(_sample_job())
            upsert_job(_sample_job())
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM jobs WHERE id = 'abc123'").fetchone()[0]
        conn.close()
        assert count == 1

    def test_different_url_creates_new_row(self, tmp_db):
        with patch("db.DB_PATH", tmp_db):
            from db import count_jobs, upsert_job
            upsert_job(_sample_job(id="id1", url="https://example.com/job/1"))
            upsert_job(_sample_job(id="id2", url="https://example.com/job/2"))
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        conn.close()
        assert count == 2

    def test_upsert_preserves_status_on_rediscovery(self, tmp_db):
        with patch("db.DB_PATH", tmp_db):
            from db import upsert_job
            upsert_job(_sample_job())
            # Simulate status update (e.g. after evaluation)
            conn = sqlite3.connect(tmp_db)
            conn.execute("UPDATE jobs SET status = 'should_apply' WHERE id = 'abc123'")
            conn.commit()
            conn.close()
            # Re-discover the same job
            upsert_job(_sample_job())
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT status FROM jobs WHERE id = 'abc123'").fetchone()
        conn.close()
        assert row[0] == "should_apply"


class TestEvalProvenance:
    def test_new_db_has_eval_columns(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        conn.close()
        assert {"eval_provider", "eval_model"} <= cols

    def test_migrates_old_schema(self, tmp_path):
        """A DB created before eval_provider/eval_model existed gains them, rows kept."""
        db_path = tmp_path / "old.sqlite"
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY, company TEXT NOT NULL, title TEXT NOT NULL,
                url TEXT NOT NULL, apply_url TEXT, ats TEXT NOT NULL, description TEXT,
                location TEXT, remote INTEGER, posted_at TEXT, date_added TEXT,
                discovered_at TEXT NOT NULL, fit_score INTEGER,
                status TEXT NOT NULL DEFAULT 'new', evaluation_json TEXT,
                tailored_resume_path TEXT, cover_letter_path TEXT, applied_at TEXT,
                screenshot_path TEXT, notes TEXT,
                CHECK (status IN ('new','evaluated','should_apply','should_not_apply',
                    'tailored','applied','needs_manual','blocked','error',
                    'needs_referral','asked_referral','applied_with_referral','reached_out'))
            );
            INSERT INTO jobs (id, company, title, url, ats, discovered_at, fit_score)
            VALUES ('old1', 'Acme', 'Eng', 'https://x', 'greenhouse', '2026-01-01', 80);
            """
        )
        conn.commit()
        conn.close()
        with patch("db.DB_PATH", db_path):
            from db import init_db
            init_db()
        conn = sqlite3.connect(db_path)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
        row = conn.execute(
            "SELECT fit_score, eval_provider, eval_model FROM jobs WHERE id='old1'"
        ).fetchone()
        conn.close()
        assert {"eval_provider", "eval_model"} <= cols
        assert row == (80, None, None)

    def test_update_job_evaluation_round_trip(self, tmp_db):
        with patch("db.DB_PATH", tmp_db):
            from db import update_job_evaluation, upsert_job
            upsert_job(_sample_job())
            update_job_evaluation(
                "abc123", 85, "should_apply", "{}",
                eval_provider="local", eval_model="qwen3:8b",
            )
        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT eval_provider, eval_model FROM jobs WHERE id='abc123'"
        ).fetchone()
        conn.close()
        assert row == ("local", "qwen3:8b")

    def test_update_job_evaluation_defaults_to_null(self, tmp_db):
        with patch("db.DB_PATH", tmp_db):
            from db import update_job_evaluation, upsert_job
            upsert_job(_sample_job())
            update_job_evaluation("abc123", None, "should_not_apply", "{}")
        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT eval_provider, eval_model FROM jobs WHERE id='abc123'"
        ).fetchone()
        conn.close()
        assert row == (None, None)


class TestEvalModeMigration:
    _OLD_SCHEMA = """
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY, company TEXT NOT NULL, title TEXT NOT NULL,
            url TEXT NOT NULL, apply_url TEXT, ats TEXT NOT NULL, description TEXT,
            location TEXT, remote INTEGER, posted_at TEXT, date_added TEXT,
            discovered_at TEXT NOT NULL, fit_score INTEGER,
            status TEXT NOT NULL DEFAULT 'new', evaluation_json TEXT,
            eval_provider TEXT, eval_model TEXT,
            tailored_resume_path TEXT, cover_letter_path TEXT, applied_at TEXT,
            screenshot_path TEXT, notes TEXT,
            CHECK (status IN ('new','evaluated','should_apply','should_not_apply',
                'tailored','applied','needs_manual','blocked','error',
                'needs_referral','asked_referral','applied_with_referral','reached_out'))
        );
    """

    def _seed(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.executescript(self._OLD_SCHEMA)
        rows = [
            ("empty_desc", "", 55),
            ("null_desc", None, 60),
            ("has_desc", "Real JD text", 80),
            ("hard_gated", "Real JD text", None),
        ]
        for job_id, desc, score in rows:
            conn.execute(
                "INSERT INTO jobs (id, company, title, url, ats, description, fit_score, discovered_at)"
                " VALUES (?, 'Acme', 'Eng', 'https://x', 'oracle', ?, ?, '2026-01-01')",
                (job_id, desc, score),
            )
        conn.commit()
        conn.close()

    def _modes(self, db_path):
        conn = sqlite3.connect(db_path)
        modes = dict(conn.execute("SELECT id, eval_mode FROM jobs"))
        conn.close()
        return modes

    def test_backfill(self, tmp_path):
        db_path = tmp_path / "old.sqlite"
        self._seed(db_path)
        with patch("db.DB_PATH", db_path):
            from db import init_db
            init_db()
        assert self._modes(db_path) == {
            "empty_desc": "title_only",
            "null_desc": "title_only",
            "has_desc": "jd",
            "hard_gated": None,
        }

    def test_backfill_runs_once(self, tmp_path):
        """A later-fetched description must not relabel an existing title-only score."""
        db_path = tmp_path / "old.sqlite"
        self._seed(db_path)
        with patch("db.DB_PATH", db_path):
            from db import init_db
            init_db()
            conn = sqlite3.connect(db_path)
            conn.execute("UPDATE jobs SET description = 'Fetched later' WHERE id = 'null_desc'")
            conn.commit()
            conn.close()
            init_db()
        assert self._modes(db_path)["null_desc"] == "title_only"

    def test_update_job_evaluation_stores_mode(self, tmp_db):
        with patch("db.DB_PATH", tmp_db):
            from db import update_job_evaluation, upsert_job
            upsert_job(_sample_job())
            update_job_evaluation("abc123", 60, "should_not_apply", "{}", eval_mode="title_only")
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT eval_mode FROM jobs WHERE id='abc123'").fetchone()
        conn.close()
        assert row == ("title_only",)
