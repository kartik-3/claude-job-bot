"""Tests for the dashboard pipeline API (Django test client, temp DB)."""
import os
from unittest.mock import patch

import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "dashboard.settings")

import django  # noqa: E402

django.setup()

from django.test import Client  # noqa: E402

import pipeline  # noqa: E402
from dashboard import runner as runner_mod  # noqa: E402


@pytest.fixture
def client(tmp_path):
    with patch("db.DB_PATH", tmp_path / "jobs.sqlite"):
        from db import init_db
        init_db()
        # Fresh runner per test so state doesn't leak.
        with patch.object(runner_mod, "runner", runner_mod.TaskRunner()), \
             patch("dashboard.views.runner", runner_mod.runner):
            yield Client()


def _post(client, url, body=None):
    return client.post(url, data=body or {}, content_type="application/json")


def test_apply_live_requires_confirm(client):
    resp = _post(client, "/api/tasks/apply/", {"submit": True})
    assert resp.status_code == 400
    assert "confirm" in resp.json()["error"]


def test_apply_live_with_wrong_confirm_rejected(client):
    resp = _post(client, "/api/tasks/apply/", {"submit": True, "confirm": "yes"})
    assert resp.status_code == 400


def test_apply_preflight_missing_field_answers(client, tmp_path):
    with patch.object(pipeline, "FIELD_ANSWERS_PATH", tmp_path / "none.yaml"):
        resp = _post(client, "/api/tasks/apply/", {})
    assert resp.status_code == 400
    assert "Missing" in resp.json()["error"]


def test_apply_defaults_to_dry_run(client, tmp_path):
    fa = tmp_path / "fa.yaml"
    fa.write_text("{}")
    seen = {}

    def fake_apply(ats=None, dry_run=True, should_stop=None):
        seen["dry_run"] = dry_run
        return pipeline.ApplyResult(applied=0, dry_run=0, needs_manual=0, live=not dry_run)

    with patch.object(pipeline, "FIELD_ANSWERS_PATH", fa), \
         patch.object(pipeline, "run_apply_pipeline", fake_apply):
        resp = _post(client, "/api/tasks/apply/", {})
        assert resp.status_code == 202
        task_id = resp.json()["id"]
        for _ in range(200):
            detail = client.get(f"/api/tasks/{task_id}/").json()
            if detail["task"]["status"] != "running":
                break
    assert seen["dry_run"] is True
    assert detail["task"]["status"] == "succeeded"


def test_unknown_field_rejected(client):
    resp = _post(client, "/api/tasks/discover/", {"bogus": 1})
    assert resp.status_code == 400


def test_invalid_json_rejected(client):
    resp = client.post("/api/tasks/discover/", data="{not json", content_type="application/json")
    assert resp.status_code == 400


def test_busy_returns_409(client):
    import threading
    gate = threading.Event()

    def slow(companies, should_stop=None):
        gate.wait(5)
        return pipeline.DiscoverResult()

    with patch.object(pipeline, "run_discover", slow):
        first = _post(client, "/api/tasks/discover/", {})
        assert first.status_code == 202
        second = _post(client, "/api/tasks/discover/", {})
        assert second.status_code == 409
        gate.set()


def test_clear_requires_confirm(client):
    assert client.delete("/api/jobs/clear/", data="{}", content_type="application/json").status_code == 400
    ok = client.delete(
        "/api/jobs/clear/", data='{"confirm": "DELETE"}', content_type="application/json"
    )
    assert ok.status_code == 200
    assert ok.json() == {"deleted": 0}


def test_status_and_report(client):
    from db import upsert_job
    upsert_job({
        "id": "a", "company": "Acme", "title": "Eng", "url": "https://x/1",
        "apply_url": None, "ats": "greenhouse", "description": "", "location": "",
        "remote": None, "posted_at": None,
    })
    status = client.get("/api/status/?companies=1").json()
    assert status["total"] == 1 and status["by_status"] == {"new": 1}
    assert client.get("/api/report/").json() == []  # 'new' jobs aren't in the report
    assert client.get("/api/report/?status=bogus").status_code == 400
    csv_resp = client.get("/api/report/?format=csv")
    assert csv_resp["Content-Type"].startswith("text/csv")


def test_task_not_found(client):
    assert client.get("/api/tasks/nope/").status_code == 404
    assert _post(client, "/api/tasks/nope/cancel/").status_code == 404


def test_jobs_list_includes_eval_fields(client):
    from db import update_job_evaluation, upsert_job
    upsert_job({
        "id": "a", "company": "Acme", "title": "Eng", "url": "https://x/1",
        "apply_url": None, "ats": "oracle", "description": "", "location": "",
        "remote": None, "posted_at": None,
    })
    update_job_evaluation(
        "a", 60, "should_not_apply", "{}",
        eval_provider="local", eval_model="qwen3:8b", eval_mode="title_only",
    )
    job = client.get("/api/jobs/").json()[0]
    assert job["eval_mode"] == "title_only"
    assert job["eval_provider"] == "local"
    assert job["eval_model"] == "qwen3:8b"


def test_regate_defaults_to_dry_run(client):
    seen = {}

    def fake(apply=False, should_stop=None):
        seen["apply"] = apply
        return pipeline.RegateResult(apply=apply)

    with patch.object(pipeline, "run_regate", fake), \
         patch.object(pipeline, "preflight_regate", lambda: None):
        resp = _post(client, "/api/tasks/regate/", {})
        assert resp.status_code == 202
        assert resp.json()["params"] == {"apply": False}
        client.post(f"/api/tasks/{resp.json()['id']}/cancel/")
    import time
    for _ in range(50):
        if "apply" in seen:
            break
        time.sleep(0.02)
    assert seen["apply"] is False


def test_regate_apply_flag_passed_through(client):
    with patch.object(pipeline, "run_regate", lambda apply=False, should_stop=None: pipeline.RegateResult(apply=apply)), \
         patch.object(pipeline, "preflight_regate", lambda: None):
        resp = _post(client, "/api/tasks/regate/", {"apply": True})
        assert resp.status_code == 202
        assert resp.json()["params"] == {"apply": True}


def test_regate_requires_preferences(client, tmp_path):
    with patch.object(pipeline, "PREFS_PATH", tmp_path / "missing.yaml"):
        assert _post(client, "/api/tasks/regate/", {}).status_code == 400


def test_regate_rejects_unknown_field(client):
    assert _post(client, "/api/tasks/regate/", {"submit": True}).status_code == 400
