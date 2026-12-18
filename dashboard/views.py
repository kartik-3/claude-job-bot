import io
import json
from datetime import datetime, timezone

from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from pydantic import BaseModel, ConfigDict, ValidationError

import pipeline
from dashboard.runner import TaskBusyError, runner
from db import STATUSES, get_connection


_LIST_COLS = """
    id, company, title, status, fit_score, ats,
    location, remote, posted_at, date_added, url, apply_url, notes, applied_at,
    eval_mode, eval_provider, eval_model
"""


def jobs_list(request: object) -> JsonResponse:
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT {_LIST_COLS} FROM jobs"
            " ORDER BY COALESCE(fit_score, -1) DESC, company, title"
        ).fetchall()
    return JsonResponse([dict(r) for r in rows], safe=False)


@csrf_exempt
@require_http_methods(["PATCH"])
def job_update(request: object, job_id: str) -> JsonResponse:
    data = json.loads(request.body)
    new_status = data.get("status")
    if new_status not in STATUSES:
        return JsonResponse({"error": f"Invalid status: {new_status}"}, status=400)

    now = datetime.now(timezone.utc).isoformat()
    with get_connection() as conn:
        if new_status == "applied":
            conn.execute(
                "UPDATE jobs SET status = ?, applied_at = ? WHERE id = ?",
                (new_status, now, job_id),
            )
        else:
            conn.execute(
                "UPDATE jobs SET status = ? WHERE id = ?",
                (new_status, job_id),
            )
    return JsonResponse({"ok": True})


# ---------------------------------------------------------------------------
# Pipeline commands
#
# These endpoints are unauthenticated and csrf-exempt like the ones above: the
# server only binds to 127.0.0.1 (see `serve`). Don't expose it on a network.
# ---------------------------------------------------------------------------

APPLY_CONFIRM = "SUBMIT"
CLEAR_CONFIRM = "DELETE"


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DiscoverBody(_Body):
    companies: list[str] | None = None


class EvaluateBody(_Body):
    companies: list[str] | None = None
    days: int | None = None
    locations: list[str] | None = None
    job_id: str | None = None


class RegateBody(_Body):
    apply: bool = False


class TailorBody(_Body):
    pass


class ApplyBody(_Body):
    ats: str | None = None
    submit: bool = False
    confirm: str | None = None


class ClearBody(_Body):
    confirm: str | None = None


def _parse(model: type[_Body], request: object) -> _Body | JsonResponse:
    try:
        raw = json.loads(request.body or b"{}")
        return model.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        detail = exc.errors() if isinstance(exc, ValidationError) else str(exc)
        return JsonResponse({"error": "Invalid request body", "detail": detail}, status=400)


def _clean_list(values: list[str] | None) -> list[str] | None:
    cleaned = [v.strip() for v in values or [] if v.strip()]
    return cleaned or None


def _start(command: str, params: dict, fn) -> JsonResponse:
    try:
        task = runner.start(command, params, fn)
    except TaskBusyError as exc:
        return JsonResponse(
            {"error": f"Another task is already running ({exc})"}, status=409
        )
    return JsonResponse(task.model_dump(), status=202)


@csrf_exempt
@require_http_methods(["POST"])
def task_discover(request: object) -> JsonResponse:
    body = _parse(DiscoverBody, request)
    if isinstance(body, JsonResponse):
        return body
    companies = _clean_list(body.companies)
    return _start(
        "discover", {"companies": companies},
        lambda stop: pipeline.run_discover(companies, should_stop=stop),
    )


@csrf_exempt
@require_http_methods(["POST"])
def task_evaluate(request: object) -> JsonResponse:
    body = _parse(EvaluateBody, request)
    if isinstance(body, JsonResponse):
        return body
    try:
        pipeline.preflight_evaluate()
    except pipeline.PipelineError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    params = {
        "companies": _clean_list(body.companies),
        "days": body.days,
        "locations": _clean_list(body.locations),
        "job_id": (body.job_id or "").strip() or None,
    }
    return _start(
        "evaluate", params,
        lambda stop: pipeline.run_evaluate(should_stop=stop, **params),
    )


@csrf_exempt
@require_http_methods(["POST"])
def task_regate(request: object) -> JsonResponse:
    body = _parse(RegateBody, request)
    if isinstance(body, JsonResponse):
        return body
    try:
        pipeline.preflight_regate()
    except pipeline.PipelineError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return _start(
        "regate", {"apply": body.apply},
        lambda stop: pipeline.run_regate(apply=body.apply, should_stop=stop),
    )


@csrf_exempt
@require_http_methods(["POST"])
def task_tailor(request: object) -> JsonResponse:
    body = _parse(TailorBody, request)
    if isinstance(body, JsonResponse):
        return body
    try:
        pipeline.preflight_tailor()
    except pipeline.PipelineError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    # Interactive approve/reject is not available over the API yet (planned next
    # phase), so tailoring always runs without review here.
    return _start(
        "tailor", {}, lambda stop: pipeline.run_tailor(review=False, should_stop=stop)
    )


@csrf_exempt
@require_http_methods(["POST"])
def task_apply(request: object) -> JsonResponse:
    body = _parse(ApplyBody, request)
    if isinstance(body, JsonResponse):
        return body
    if body.submit and body.confirm != APPLY_CONFIRM:
        return JsonResponse(
            {"error": f"Live submission requires confirm='{APPLY_CONFIRM}'"}, status=400
        )
    try:
        pipeline.preflight_apply()
    except pipeline.PipelineError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    ats = (body.ats or "").strip() or None
    return _start(
        "apply", {"ats": ats, "submit": body.submit},
        lambda stop: pipeline.run_apply_pipeline(
            ats=ats, dry_run=not body.submit, should_stop=stop
        ),
    )


@require_http_methods(["GET"])
def tasks_list(request: object) -> JsonResponse:
    return JsonResponse([t.model_dump() for t in runner.list()], safe=False)


@require_http_methods(["GET"])
def task_detail(request: object, task_id: str) -> JsonResponse:
    try:
        since = max(0, int(request.GET.get("since", 0)))
    except ValueError:
        since = 0
    found = runner.get(task_id, since)
    if found is None:
        return JsonResponse({"error": "Task not found"}, status=404)
    task, lines = found
    return JsonResponse({"task": task.model_dump(), "lines": lines, "next": since + len(lines)})


@csrf_exempt
@require_http_methods(["POST"])
def task_cancel(request: object, task_id: str) -> JsonResponse:
    task = runner.cancel(task_id)
    if task is None:
        return JsonResponse({"error": "Task not found"}, status=404)
    return JsonResponse(task.model_dump())


@require_http_methods(["GET"])
def status_view(request: object) -> JsonResponse:
    include = request.GET.get("companies") in ("1", "true")
    return JsonResponse(pipeline.status_summary(include_companies=include))


@require_http_methods(["GET"])
def report_view(request: object) -> HttpResponse:
    try:
        rows = pipeline.report_rows(request.GET.get("status") or None)
    except pipeline.PipelineError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    if request.GET.get("format") == "csv":
        buf = io.StringIO()
        pipeline.write_report_csv(rows, buf)
        resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="report.csv"'
        return resp
    return JsonResponse(rows, safe=False)


@csrf_exempt
@require_http_methods(["DELETE"])
def jobs_clear(request: object) -> JsonResponse:
    body = _parse(ClearBody, request)
    if isinstance(body, JsonResponse):
        return body
    if body.confirm != CLEAR_CONFIRM:
        return JsonResponse(
            {"error": f"Clearing requires confirm='{CLEAR_CONFIRM}'"}, status=400
        )
    if runner.is_busy():
        return JsonResponse({"error": "A task is running — wait or cancel it first"}, status=409)
    return JsonResponse({"deleted": pipeline.clear_jobs()})
