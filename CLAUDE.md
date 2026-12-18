# CLAUDE.md

See PLAN.md for architecture. Read it at phase start only.

## Code
- Python 3.11+, PEP8, ruff format
- Type hints on all signatures
- Pydantic v2 for all structured data (LLM responses, config, DB rows)
- `pathlib.Path` for all paths
- `logging` not `print`; level via `--verbose`
- YAML for human config, `.env` for secrets

## Tests
- pytest in `tests/`
- Test: scraper parsing (fixtures, no live calls), evaluator schema, field matcher, DB dedupe
- Skip Playwright unit tests; use dry-runs instead

## Git
- Branch per phase: `phase-N-name`
- Commit format: `phase-N: imperative summary`
- Verify no `profile/`, `db/`, `outputs/`, `.env` staged before every commit
- No direct pushes to `main`

## Hard Security Rules (non-negotiable)
- `profile/` is gitignored — never commit it
- Never commit `.env`
- Never log resume content, API keys, or field_answers values
- Resume goes only to: Anthropic API, a local model server on localhost (Ollama), the specific ATS form being applied to
- No credential/cookie/session storage for any job site
- CAPTCHA encountered → `status=needs_manual`, move on

## Auto-Apply Rules
- Required field can't be mapped → abort, log to `outputs/unknowns.yaml`, `status=needs_manual`
- `apply` defaults to `--dry-run`; real submission requires `--submit`
- Screenshot pre- and post-submit → `outputs/screenshots/`
- Max 1 live submission per 30s; no parallelism
- Log every field decision: `(label, matched_key, value_source)`
- Never estimate/guess on a required field

## Pipeline & Dashboard API
- Command logic lives in `pipeline.py` (callable, no `print`/`input`/`sys.exit`); `main.py` `cmd_*` and `dashboard/views.py` are thin wrappers. Add new command logic there, not inline in either
- User-fixable problems raise `PipelineError`; the CLI turns it into `logging.error` + exit 1, the runner into a `failed` task
- Long loops accept an optional `should_stop` callback and poll it between units of work
- All API-triggered work goes through `dashboard/runner.py`: one task at a time, plain thread (Playwright sync API can't run on an event loop), failures caught and logged, never crash the server
- Destructive/outward actions need a typed confirm token server-side, not just in the UI: live apply `confirm="SUBMIT"`, clear `confirm="DELETE"`. `run_apply(dry_run=False)` has no guard of its own
- API stays local-only (127.0.0.1, no auth, csrf-exempt). Never bind it to a network interface
- Never log resume content or `field_answers` values in task logs: the runner exposes them to the browser
- Tailor via API runs without review until the approve/reject step is built (see PLAN.md Phase 8)
- Don't commit SQLite side files (`db/*.sqlite-wal`, `-shm`); they are gitignored

## LLM Calls
- All LLM calls go through `llm.py` (never call Anthropic/Ollama directly from a module)
- Provider is chosen per task via env (`EVAL_PROVIDER`, `FIELD_MATCH_PROVIDER`, `TAILOR_PROVIDER`, global `LLM_PROVIDER`); defaults: eval/field_match=`local` (Ollama `qwen3:8b`), tailor=`claude`
- No silent local→Claude fallback; a failed local call returns None and the normal retry/skip logic applies
- Default Claude model: `claude-sonnet-4-5`
- Record `eval_provider`/`eval_model` in the DB for every LLM-scored job
- Always request JSON; validate with Pydantic; retry once on parse fail; skip on second fail
- Prompts in `prompts.py` per module, never inline strings
- LLM sets `should_apply` in DB only; it never triggers submission directly

## Dependencies
- Ask before adding; pin versions with comment explaining why

## Workflow
- Read files before editing; check for existing logic before adding
- For non-trivial changes: describe plan, wait for confirmation, then edit
- Flag unrelated issues; don't silently fix them
- Update PLAN.md if scope changes

## Non-Goals (push back if asked)
- LinkedIn/Indeed/Glassdoor scraping
- Auth bypass, CAPTCHA solving, credential storage
- Custom scrapers for Apple/Google/Meta/Netflix career pages
→ Alternative: manual queue