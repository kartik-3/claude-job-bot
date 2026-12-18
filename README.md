# job-bot

A personal job application bot that discovers roles from target companies, scores them against your resume, tailors your resume for good matches, and auto-applies where possible — queuing the rest for manual review.

**Company-first, not board-first.** Jobs are pulled directly from ATS platforms (Greenhouse, Lever, Ashby, Workday, Amazon, Oracle HCM) via their public APIs, not scraped from LinkedIn or Indeed.

---

## What it does

| Phase | Command | What happens |
|-------|---------|-------------|
| 1 | `discover` | Fetches current openings from `sources.yaml`; pre-filters by title, location, age, and tech keywords using your preferences before storing |
| 2 | `evaluate` | Hard-gates remaining jobs (seniority, excluded titles); scores survivors against your resume via a local Ollama model (default) or Claude; marks `should_apply` / `should_not_apply` |
| 3 | `tailor` | Generates a tailored resume PDF + cover letter per good-fit job (Claude by default) |
| 4 | `apply` | Fills and submits ATS forms via Playwright; aborts on unknown fields |
| — | `status` | Shows job counts by status |
| — | `report` | Shows all evaluated jobs ranked by fit score; exportable to CSV |
| — | `clear` | Deletes all records from the database (prompts for confirmation) |
| — | `serve` | Starts the Django API server for the web dashboard |

---

## Setup

**Requirements:** Python 3.11+, Node.js 18+ (for the dashboard), [Playwright](https://playwright.dev/python/)

```bash
git clone https://github.com/kartik-3/claude-job-bot.git
cd claude-job-bot

python3 -m venv .venv
source .venv/bin/activate

pip install -r requirements.txt
playwright install chromium

cp .env.example .env          # add your ANTHROPIC_API_KEY (needed only for tasks routed to Claude)
```

### Local LLM (Ollama)

`evaluate` and the `apply` field matcher use a local model by default, which saves Claude tokens. `tailor` stays on Claude unless you change it (see [LLM providers](#llm-providers)).

```bash
brew install ollama
brew services start ollama      # or, in another terminal: ollama serve
ollama pull qwen3:8b            # one model per command; ~5GB
```

On a 16GB Mac an 8B model at Q4 fits comfortably; avoid 14B and larger. Pick a model that supports turning thinking off (`qwen3:8b` does; the newer thinking-only `qwen3:4b` build does not).

### PDF rendering (required for `tailor`)

The tailor module renders resumes to PDF using pandoc. Without it, resumes are saved as styled HTML (which you can print to PDF from a browser).

**macOS:**
```bash
brew install pandoc
brew install --cask basictex   # minimal LaTeX for pandoc's PDF engine
```

**Linux:**
```bash
sudo apt install pandoc texlive-xetex
```

Alternatively, install [pango](https://pango.gnome.org/) (`brew install pango`) to use WeasyPrint instead — both renderers are tried automatically.

Create your profile (gitignored — never committed):

```bash
mkdir -p profile/cover_letters
cp profile_templates/resume.example.md                  profile/resume.md
cp profile_templates/preferences.example.yaml           profile/preferences.yaml
cp profile_templates/field_answers.example.yaml         profile/field_answers.yaml
cp profile_templates/cover_letter_template.example.md   profile_templates/cover_letter_template.md
cp profile_templates/cover_letter_fallback.example.md   profile_templates/cover_letter_fallback.md
# Edit each file with your real information
```

Edit `sources.yaml` to add the companies you want to track.

**Finding the right slug for each ATS:**

| ATS | Slug format | Example |
|-----|-------------|---------|
| Greenhouse | `{slug}` from `boards.greenhouse.io/{slug}/jobs` | `anthropic` |
| Lever | `{slug}` from `jobs.lever.co/{slug}` | `linear` |
| Ashby | `{slug}` from `jobs.ashbyhq.com/{slug}` | `figma` |
| Workday | `{tenant}.wd{n}/{site}` from `{tenant}.wd{n}.myworkdayjobs.com/{site}/jobs` | `nvidia.wd5/NVIDIAExternalCareerSite` |
| Amazon | Comma-separated ISO-3166-alpha-3 country codes | `USA` or `USA,IND` |
| Oracle HCM | `{tenant}/{siteNumber}` from `{tenant}.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/{siteNumber}` | `jpmc/CX_1001` |

If you're unsure which ATS a company uses, run the auto-detector (see below).

---

## Running the bot

```bash
# Check database state (totals by pipeline status)
python main.py status

# Show per-company breakdown — how many jobs scraped per company,
# and how many are to-apply / rejected / still pending evaluation
python main.py status --companies

# Check which companies in sources.yaml are reachable and suggest fixes for broken ones
python main.py detect

# Test a specific company only
python main.py detect --company Uber

# Pull new jobs from all sources, pre-filtered by profile/preferences.yaml
python main.py discover

# Discover for specific companies only (case-insensitive substring match)
python main.py discover --company "JP Morgan"
python main.py discover --company "amazon,anthropic"

# Score new jobs against your resume
python main.py evaluate

# Evaluate specific companies only
python main.py evaluate --company "JP Morgan,Oracle"

# Only jobs added within the last N days
python main.py evaluate --days 7

# Only jobs at certain locations
python main.py evaluate --location "India,Bengaluru"

# Re-evaluate a single job by ID (regardless of current status)
python main.py evaluate --id a3f8c2d1

# Combinable
python main.py evaluate --company "Oracle" --days 3 --location "India"

# Generate tailored resume PDFs + cover letters for good-fit jobs
python main.py tailor

# Pause for manual approval before saving each result (recommended for first run)
python main.py tailor --review

# Dry-run auto-apply (screenshots only, nothing submitted)
python main.py apply

# Actually submit applications (use carefully)
python main.py apply --submit

# Limit apply to one ATS platform
python main.py apply --ats greenhouse

# Re-apply your current location/seniority/role filters to jobs already in the DB
# (dry run: lists what would change)
python main.py regate

# Mark the failing ones should_not_apply (backs up the DB to db/jobs.backup-*.sqlite first)
python main.py regate --apply

# Delete all jobs from the database (will prompt for confirmation)
python main.py clear
```

### Logging

Control log verbosity with `-l` / `--log` (applies to any command):

```bash
python main.py -l d discover   # debug — most verbose, shows module names
python main.py -l i discover   # info  — default
python main.py -l w discover   # warn  — warnings and errors only
python main.py -l e discover   # error — errors only
```

| Flag | Level | When to use |
|------|-------|-------------|
| `-l d` | DEBUG | Tracing exactly what the scraper / LLM / form-filler is doing |
| `-l i` | INFO | Progress updates and per-job decisions |
| `-l w` | WARNING | Only see things that need attention |
| `-l e` | ERROR | Only failures (default — silent normal runs) |

### Viewing and exporting results

```bash
# Show all evaluated jobs ranked by fit score (terminal table)
python main.py report

# Filter by status
python main.py report --status should_apply        # only recommended roles
python main.py report --status should_not_apply    # only rejected roles (useful for sanity-checking)
python main.py report --status tailored            # roles with tailored resumes ready
python main.py report --status needs_manual        # roles that need manual application

# Export to CSV — opens directly in Excel or Google Sheets
python main.py report --output results.csv
python main.py report --status should_apply --output shortlist.csv

# The CSV columns are:
#   score     — fit score 0–100 (blank if rejected by hard gate before LLM scoring)
#   eval_mode — jd (scored on the full description) or title_only (no JD available); blank if not LLM-scored
#   status    — current pipeline status
#   company   — company name
#   title     — job title
#   url       — direct link to the job / application page
#   notes     — one-line reasoning from the evaluating model, or hard-gate rejection reason
```

After each run, check `outputs/manual_queue.md` for jobs that need manual attention (auth-required ATS, unknown form fields, CAPTCHAs).

---

## Web dashboard

A local React + Django dashboard for browsing jobs, filtering, updating status, and running the pipeline (`discover`, `evaluate`, `regate`, `tailor`, `apply`, `status`, `report`, `clear`) without the CLI.

The dashboard has two tabs: **Jobs** (the table) and **Pipeline** (run commands and see results).

### Start the dashboard

```bash
# Terminal 1 — Django API (port 8000)
python main.py serve

# Terminal 2 — React dev server (port 5173)
cd dashboard/frontend
npm install   # first time only
npm run dev
```

Open [http://localhost:5173](http://localhost:5173).

### Features

- **Stats bar** — live counts for `should_apply`, `tailored`, `applied`, `needs_manual`
- **Multi-select filters** — filter by multiple statuses, companies, or ATS platforms simultaneously
  - **Keep only** mode — show only rows matching your selection (default)
  - **Exclude** mode — hide rows matching your selection
  - **Select all** / **Clear** buttons for quick bulk selection
- **Text filters** — substring search on title, location, and date added
- **Column visibility** — "Columns" button in the header lets you show or hide any column; badge shows how many are hidden
- **Inline status editing** — change a job's status from the dropdown; saved immediately to SQLite
- **Sortable columns** — click any column header to sort ascending/descending
- **Color-coded scores** — green ≥ 75, yellow 50–74, red < 50
- **Remote badge** — remote-eligible roles are highlighted inline
- **Links** — direct links to the job listing and application page
- **Job ID** — last column shows the first 8 chars; click to copy the full ID to clipboard (flashes green to confirm)
- **Pagination** — 50 rows per page

### Pipeline tab

| Card / section | Same as CLI | Notes |
|----------------|-------------|-------|
| Discover | `discover [--company]` | Blank companies = all of `sources.yaml` |
| Evaluate | `evaluate [--company --days --location --id]` | Needs `profile/preferences.yaml` and `profile/resume.md` |
| Re-apply filters | `regate [--apply]` | **Preview** lists what would change; **Apply changes…** marks failing jobs `should_not_apply` after backing up the DB. Jobs you have tailored, applied to or moved into a referral stage are never touched |
| Tailor | `tailor` | Runs **without** per-document review. The approve/reject step is not in the UI yet; use `python main.py tailor --review` for that |
| Apply | `apply [--ats] [--submit]` | **Dry run** by default. "Submit for real…" needs you to type `SUBMIT` |
| Status | `status --companies` | Counts per status, optional per-company breakdown |
| Report | `report [--status --output]` | Table plus **Download CSV** |
| Clear all jobs | `clear` | Needs you to type `DELETE`; refused while a task is running |

Behaviour to know about:
- **One task at a time.** Starting a second returns a "busy" message. This keeps live submissions sequential (one per 30s) and avoids database write contention.
- **Live logs** stream into the task panel (polled every second). Recent runs stay selectable until the server restarts.
- **Cancel** stops between companies, jobs, or applications. A call already in flight (an LLM request or a browser page) finishes first, so the status shows "cancelling…" for a moment.
- **Failures don't take the server down.** An exception becomes a `failed` task with the error shown and the traceback in the server log. Missing profile files are reported up front (HTTP 400) instead of failing mid-run.
- **Local only.** The API has no authentication and is bound to `127.0.0.1`. Don't expose it on a network.

### API

All endpoints are JSON unless noted. The CLI and the API share the same functions in `pipeline.py`.

| Method & path | Purpose |
|---------------|---------|
| `GET /api/jobs/`, `PATCH /api/jobs/<id>/` | List jobs, update a job's status |
| `POST /api/tasks/discover/` | `{companies?: [..]}` |
| `POST /api/tasks/evaluate/` | `{companies?, days?, locations?, job_id?}` |
| `POST /api/tasks/tailor/` | `{}` |
| `POST /api/tasks/apply/` | `{ats?, submit?, confirm?}`; `submit: true` also needs `confirm: "SUBMIT"` |
| `GET /api/tasks/`, `GET /api/tasks/<id>/?since=N` | Recent tasks; one task plus log lines after index `N` |
| `POST /api/tasks/<id>/cancel/` | Request cancellation |
| `GET /api/status/?companies=1` | Status counts (and company breakdown) |
| `GET /api/report/?status=&format=csv` | Report rows as JSON, or a CSV download |
| `DELETE /api/jobs/clear/` | `{confirm: "DELETE"}` deletes every job |

Task start endpoints return `202` with the task, `409` if another task is running, and `400` for invalid input or missing profile files.

---

## How discover pre-filtering works

When `profile/preferences.yaml` exists, `discover` drops non-matching jobs before they reach the database — saving LLM calls and keeping the DB clean.

### Age filter

Jobs are silently dropped if they are too old:

| ATS | Max age |
|-----|---------|
| Workday | 30 days |
| All others (Greenhouse, Lever, Ashby, Amazon, Oracle HCM) | 60 days |

Workday returns relative dates (`Posted Today`, `Posted 5 Days Ago`, `Posted 30+ Days Ago`) which are converted to ISO dates at scrape time. `30+ Days Ago` jobs are dropped immediately.

### Preference filter

A job is filtered out if any of these checks fail:

| Check | Source field | Configured in |
|-------|-------------|---------------|
| Title is in `excluded_titles` | `title` | `preferences.yaml` → `excluded_titles` |
| Seniority too high (Staff, Principal, VP…) | `title` | `preferences.yaml` → `over_seniority_tokens` |
| Seniority too low (Junior, Intern…) | `title` | `preferences.yaml` → `under_seniority_tokens` + `seniority.min` |
| Title doesn't match any `target_roles` | `title` | `preferences.yaml` → `target_roles` |
| Location doesn't match | `location` | `preferences.yaml` → `locations`, `remote_ok`, `india_cities` |
| Description has none of your `tech_keywords` | `description` | `preferences.yaml` → `tech_keywords` |

All string comparisons use word-token matching (not character substrings) to avoid false negatives. `tech_keywords` entries are treated as regex patterns — plain strings work as before, but you can write patterns like `kubernetes\|k8s` or `react(js)?` to match variations.

Jobs with no description (e.g. Workday, Oracle HCM, Amazon) bypass the keyword check and go straight to LLM evaluation.

On each `discover` run, any existing `status=new` jobs in the DB that no longer pass the preference filter are retroactively marked `should_not_apply` — so tightening your preferences takes effect immediately without re-scraping.

If `profile/preferences.yaml` is missing, all scraped jobs are stored (with a warning).

---

## How evaluation works

For every `status=new` job that survived discovery filtering, `evaluate` runs two stages:

1. **Hard gate (no LLM)** — re-runs the same title/seniority/location checks as discovery (catches any that slipped through without preferences), plus checks `excluded_titles`. Failures are marked `should_not_apply` instantly with a reason, no API call made.

2. **LLM scoring** — The configured model (see [LLM providers](#llm-providers)) receives your resume, the JD, and your preferences (seniority range, locations, fit threshold). It returns a structured JSON score with matched requirements, concerns, and a `should_apply` boolean. Jobs scoring below `fit_score_threshold` (default 70) are marked `should_not_apply`. The local provider uses JSON-schema-constrained output; responses are still validated and retried once.

   Jobs with no description (Workday, Oracle HCM, Amazon) skip the keyword filter and are scored with a title-only prompt that returns a conservative score in the 45–75 range rather than a misleading zero. Hard-gate and keyword-gate rejections record `fit_score = NULL`, shown as `—` in the dashboard.

---

## LLM providers

All LLM calls go through `llm.py`, which picks a provider per task:

| Task | Used by | Default provider | Default model |
|------|---------|------------------|---------------|
| `eval` | `evaluate` | local (Ollama) | `qwen3:8b` |
| `field_match` | `apply` (semantic fallback for unmapped form fields) | local (Ollama) | `qwen3:8b` |
| `tailor` | `tailor` | Claude | `claude-sonnet-4-5` |

Configure in `.env` (see `.env.example` for the full list). Precedence: task variable, then global, then default.

- `EVAL_PROVIDER`, `FIELD_MATCH_PROVIDER`, `TAILOR_PROVIDER` — `local` or `claude`
- `LLM_PROVIDER` — optional global override for all tasks
- `LOCAL_MODEL_EVAL`, `LOCAL_MODEL_FIELD_MATCH`, `LOCAL_MODEL_TAILOR` — Ollama model names
- `OLLAMA_HOST` — defaults to `http://localhost:11434`

Notes:
- **No automatic fallback** from local to Claude. If Ollama is down or the model is missing, the call fails with a clear error and the job is skipped or marked `error`; no Claude tokens are spent.
- Each LLM-scored job records `eval_provider` and `eval_model` in the DB, so scores from different models can be compared. Rows scored before this was added have these as empty.
- Small local models score less consistently than Claude. Spot-check scores before relying on them, and switch with `EVAL_PROVIDER=claude` if quality is not good enough.

---

## Supported ATS platforms

| ATS | Discovery | Auto-apply | Notes |
|-----|-----------|------------|-------|
| Greenhouse | ✅ | ✅ | |
| Lever | ✅ | ✅ | |
| Ashby | ✅ | ✅ | |
| Workday | ✅ | ⚠️ manual | Requires Workday account login to apply |
| Amazon | ✅ | ⚠️ manual | Applications via account.amazon.com |
| Oracle HCM | ✅ | ⚠️ manual | Requires Oracle account login to apply |
| Custom / other | ❌ | ❌ | Added to manual queue automatically |

---

## Project structure

```
sources.yaml              # companies + ATS type (edit this)
profile/                  # your resume, preferences, form answers (gitignored)
  cover_letters/          # per-job tailored cover letters (gitignored)
profile_templates/        # template files to copy from
scrapers/                 # ATS API clients
  greenhouse.py           # Greenhouse public jobs API
  lever.py                # Lever public postings API
  ashby.py                # Ashby public job board API
  workday.py              # Workday public search API (POST-based, per-tenant)
  amazon.py               # Amazon Jobs public search API (by country code)
  oracle.py               # Oracle HCM Cloud CE REST API (tenant/siteNumber slug)
llm.py                    # provider routing: local Ollama or Claude, per task
pipeline.py               # callable commands shared by the CLI and the dashboard API
evaluator/                # LLM-powered fit scoring + pre-filters
  filters.py              # hard_gate and keyword_matches — used by both discover and evaluate
tailor/                   # resume tailoring + PDF rendering + cover letter generation
applier/                  # Playwright form automation
dashboard/                # web dashboard
  views.py                # Django API: jobs, pipeline tasks, status, report, clear
  runner.py               # single-flight background task runner (logs, cancel, failure handling)
  frontend/               # Vite + React app (Jobs tab + Pipeline tab)
db/                       # SQLite database (gitignored)
outputs/                  # tailored PDFs, screenshots, logs (gitignored)
```

---

## Safety rules

- Profile data (`profile/`) is gitignored and never committed.
- `apply` defaults to dry-run; real submissions require `--submit`.
- Unknown required form fields → abort, log to `outputs/unknowns.yaml`, mark `needs_manual`.
- CAPTCHAs → mark `needs_manual`, move on.
- Resume content is sent only to the Anthropic API, a local Ollama server on localhost, and the specific ATS form being applied to.
