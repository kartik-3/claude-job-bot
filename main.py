#!/usr/bin/env python3
"""Job application bot CLI."""

import argparse
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def cmd_detect(args: argparse.Namespace) -> None:
    """Test each company in sources.yaml and report whether its ATS config is reachable.
    For 404 companies, tries common slug/ATS variations to suggest a fix.
    """
    import requests
    import yaml
    from scrapers.base import Company

    sources_path = Path("sources.yaml")
    if not sources_path.exists():
        logging.error("sources.yaml not found")
        sys.exit(1)

    companies = [Company(**c) for c in yaml.safe_load(sources_path.read_text())]
    if args.company:
        companies = [c for c in companies if args.company.lower() in c.name.lower()]

    GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    LEVER      = "https://api.lever.co/v0/postings/{slug}"
    ASHBY      = "https://api.ashbyhq.com/posting-api/job-board/{slug}"

    UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

    def probe(url: str) -> bool:
        # One retry: sequential probing can trip rate limits / transient failures,
        # and a false "broken" costs more than a second request.
        for attempt in range(2):
            try:
                r = requests.get(url, headers=UA, timeout=10)
                if r.ok:
                    return True
                if r.status_code == 404:
                    return False
            except Exception:
                pass
            if attempt == 0:
                import time
                time.sleep(2)
        return False

    def _probe_workday(slug: str) -> bool | None:
        try:
            tenant_part, site = slug.split("/", 1)
            tenant = tenant_part.split(".", 1)[0]
        except ValueError:
            return False
        try:
            r = requests.post(
                f"https://{tenant_part}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs",
                json={"limit": 1, "offset": 0, "searchText": ""},
                headers={**UA, "Content-Type": "application/json"}, timeout=10,
            )
            return r.status_code == 200 and "total" in r.json()
        except Exception:
            return False

    def _probe_smartrecruiters(slug: str) -> bool | None:
        try:
            r = requests.get(
                f"https://api.smartrecruiters.com/v1/companies/{slug}/postings",
                params={"limit": 1}, headers=UA, timeout=10,
            )
            if r.status_code != 200:
                return False
            # SR returns 200 with totalFound=0 for ANY slug — only >0 proves it
            return True if r.json().get("totalFound", 0) > 0 else None
        except Exception:
            return False

    def _probe_oracle(slug: str) -> bool | None:
        try:
            tenant_part, site = slug.split("/", 1)
            if "." in tenant_part:
                tenant, region = tenant_part.split(".", 1)
                host = f"{tenant}.fa.{region}.oraclecloud.com"
            else:
                host = f"{tenant_part}.fa.oraclecloud.com"
            r = requests.get(
                f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions",
                params={"onlyData": "true", "finder": f"findReqs;siteNumber={site},limit=1,offset=0"},
                headers={**UA, "Accept": "application/json"}, timeout=10,
            )
            return r.status_code == 200 and bool(r.json().get("items"))
        except Exception:
            return False

    def _probe_phenom(slug: str) -> bool | None:
        try:
            r = requests.post(
                f"https://{slug}/widgets",
                json={"lang": "en_us", "ddoKey": "refineSearch", "from": 0, "jobs": True,
                      "size": 1, "pageName": "search-results", "siteType": "external",
                      "keywords": "", "global": True, "selected_fields": {}},
                headers={**UA, "Content-Type": "application/json"}, timeout=10,
            )
            return r.status_code == 200 and "refineSearch" in r.json()
        except Exception:
            return False

    def _probe_radancy(slug: str) -> bool | None:
        try:
            r = requests.get(
                f"https://{slug}/search-jobs/results",
                params={"ActiveFacetID": 0, "CurrentPage": 1, "RecordsPerPage": 1,
                        "SortCriteria": 0, "SortDirection": 1},
                headers={**UA, "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
                timeout=10,
            )
            return r.status_code == 200 and "results" in r.json()
        except Exception:
            return False

    def _probe_icims(slug: str) -> bool | None:
        host = slug.split("/", 1)[0]
        return probe(f"https://{host}/api/jobs?limit=1")

    def _probe_successfactors(slug: str) -> bool | None:
        try:
            datacenter, company_id = slug.split("/", 1)
            return probe(f"https://{datacenter}.sapsf.com/career?company={company_id}&lang=en_US")
        except ValueError:
            return False

    def _probe_amazon(slug: str) -> bool | None:
        return probe(f"https://www.amazon.jobs/en/search.json?result_limit=1&normalized_country_code[]={slug.split(',')[0]}")

    def _probe_microsoft(slug: str) -> bool | None:
        return probe(f"https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com&query=&location={slug}&start=0")

    def _probe_eightfold(slug: str) -> bool | None:
        return probe(f"https://{slug}.eightfold.ai/api/apply/v2/jobs?domain={slug}.com&num_jobs=1&start=0")

    def _probe_jobvite(slug: str) -> bool | None:
        return probe(f"https://jobs.jobvite.com/{slug}/jobs")

    # ats → probe(slug) -> True (live) | False (broken) | None (can't verify over plain HTTP)
    PROBES = {
        "greenhouse": lambda s: probe(GREENHOUSE.format(slug=s)),
        "lever": lambda s: probe(LEVER.format(slug=s)),
        "ashby": lambda s: probe(ASHBY.format(slug=s)),
        "workday": _probe_workday,
        # workday_browser sites WAF-block plain HTTP by definition — a 200 proves
        # live, but a failure proves nothing (that's why they use the browser).
        "workday_browser": lambda s: True if _probe_workday(s) else None,
        "smartrecruiters": _probe_smartrecruiters,
        "oracle": _probe_oracle,
        "phenom": _probe_phenom,
        "radancy": _probe_radancy,
        "icims": _probe_icims,
        "successfactors": _probe_successfactors,
        "amazon": _probe_amazon,
        "microsoft": _probe_microsoft,
        "eightfold": _probe_eightfold,
        "jobvite": _probe_jobvite,
        "workable": lambda s: None,  # Cloudflare JS challenge — needs the browser scraper
    }

    def slug_variants(name: str, current: str | None) -> list[str]:
        bare    = name.lower().replace(" ", "").replace("-", "").replace(".", "")
        hyphen  = name.lower().replace(" ", "-").replace(".", "")
        seen, out = set(), []
        for s in [current or "", bare, hyphen, name.lower()]:
            if s and s not in seen:
                seen.add(s)
                out.append(s)
        return out

    results = []

    for co in companies:
        probe_fn = PROBES.get(co.ats)
        if co.ats == "custom" or probe_fn is None or not co.slug:
            results.append((co.name, co.ats, co.slug, "skip", None))
            continue

        status = probe_fn(co.slug)
        if status is True:
            results.append((co.name, co.ats, co.slug, "ok", None))
            continue
        if status is None:
            results.append((co.name, co.ats, co.slug, "unverifiable", None))
            continue

        # Broken — for the simple board ATSes, try slug/ATS variations to suggest a fix
        found = []
        templates = {"greenhouse": GREENHOUSE, "lever": LEVER, "ashby": ASHBY}
        for slug in slug_variants(co.name, co.slug):
            for ats, tmpl in templates.items():
                if probe(tmpl.format(slug=slug)):
                    found.append((ats, slug))
        results.append((co.name, co.ats, co.slug, "fail", found))

    # --- Print report ---
    ok = [r for r in results if r[3] == "ok"]
    fail = [r for r in results if r[3] == "fail"]
    skip = [r for r in results if r[3] == "skip"]
    unverifiable = [r for r in results if r[3] == "unverifiable"]

    print(f"\n{'='*60}")
    print(f"ATS Detection Report — {len(companies)} companies checked")
    print(f"{'='*60}")
    print(f"  Working      : {len(ok)}")
    print(f"  Broken       : {len(fail)}")
    print(f"  Unverifiable : {len(unverifiable)}  (endpoint can't prove liveness over plain HTTP)")
    print(f"  Skipped      : {len(skip)}  (custom / no slug — manual queue)\n")

    if fail:
        print("BROKEN — the company likely migrated ATS platforms; update sources.yaml:")
        for name, ats, slug, _, found in fail:
            current = f"{ats}/{slug}" if slug else ats
            if found:
                suggestions = "  OR  ".join(f"{a}/{s}" for a, s in found)
                print(f"  {name:<30}  currently: {current}")
                print(f"  {'':30}  suggest  : {suggestions}")
            else:
                print(f"  {name:<30}  currently: {current}  → no board-ATS match; re-fingerprint the careers site")

    if unverifiable:
        print("\nUNVERIFIABLE — probably fine, but confirm via a discover run:")
        for name, ats, slug, _, _ in unverifiable:
            print(f"  {name:<30}  {ats}/{slug}")

    if ok:
        print(f"\nWORKING ({len(ok)} companies):")
        for name, ats, slug, _, _ in ok:
            print(f"  {name:<30}  {ats}/{slug}")


def _run_or_exit(fn, *args, **kwargs):
    """Call a pipeline function; turn PipelineError into a logged error + exit(1)."""
    from pipeline import PipelineError

    try:
        return fn(*args, **kwargs)
    except PipelineError as exc:
        logging.error("%s", exc)
        sys.exit(1)


def _split_csv(value: str | None) -> list[str] | None:
    return [v.strip() for v in value.split(",") if v.strip()] if value else None


def cmd_discover(args: argparse.Namespace) -> None:
    from pipeline import run_discover

    result = _run_or_exit(run_discover, _split_csv(args.company))
    print(result.summary())


def cmd_evaluate(args: argparse.Namespace) -> None:
    from pipeline import run_evaluate

    result = _run_or_exit(
        run_evaluate,
        companies=_split_csv(args.company),
        days=args.days,
        locations=_split_csv(args.location),
        job_id=args.id,
    )
    print(result.summary())


def cmd_regate(args: argparse.Namespace) -> None:
    from pipeline import run_regate

    result = _run_or_exit(run_regate, apply=args.apply)
    print(result.summary())


def cmd_tailor(args: argparse.Namespace) -> None:
    from pipeline import run_tailor

    result = _run_or_exit(run_tailor, review=args.review)
    print(result.summary())


def cmd_apply(args: argparse.Namespace) -> None:
    from pipeline import preflight_apply, run_apply_pipeline

    dry_run = not args.submit
    if not dry_run:
        # Check inputs before asking the user to confirm a real submission.
        _run_or_exit(preflight_apply)
        confirm = input("About to submit real applications. Type 'yes' to continue: ")
        if confirm.strip().lower() != "yes":
            print("Aborted.")
            sys.exit(0)

    result = _run_or_exit(run_apply_pipeline, ats=args.ats, dry_run=dry_run)
    print(result.summary())


def cmd_report(args: argparse.Namespace) -> None:
    from pipeline import report_rows, write_report_csv

    rows = _run_or_exit(report_rows, args.status or None)
    if not rows:
        print("No evaluated jobs found.")
        return

    if args.output:
        out_path = Path(args.output)
        with out_path.open("w", newline="", encoding="utf-8") as f:
            write_report_csv(rows, f)
        print(f"Saved {len(rows)} jobs to {out_path}")
        return

    # Terminal table
    W_SCORE  = 6
    W_MODE   = 10
    W_STATUS = 16
    W_CO     = 20
    W_TITLE  = 40

    header = (
        f"{'Score':>{W_SCORE}}  "
        f"{'Eval':<{W_MODE}}  "
        f"{'Status':<{W_STATUS}}  "
        f"{'Company':<{W_CO}}  "
        f"{'Title':<{W_TITLE}}  "
        f"URL"
    )
    print(header)
    print("-" * len(header))

    for row in rows:
        score = row["score"]
        score_str = f"{score:>5}" if score != "" else "    -"
        print(
            f"{score_str}  "
            f"{(row['eval_mode'].replace('_', ' ') or '-'):<{W_MODE}}  "
            f"{row['status'][:W_STATUS]:<{W_STATUS}}  "
            f"{row['company'][:W_CO]:<{W_CO}}  "
            f"{row['title'][:W_TITLE]:<{W_TITLE}}  "
            f"{row['url']}"
        )

    print(f"\n{len(rows)} jobs listed.")


def cmd_status(args: argparse.Namespace) -> None:
    from pipeline import status_summary

    summary = status_summary(include_companies=getattr(args, "companies", False))
    print(f"{summary['total']} jobs in database")
    for status, n in summary["by_status"].items():
        print(f"  {status}: {n}")

    stats = summary.get("companies")
    if not stats:
        return
    print(f"\n{len(stats)} companies scraped:\n")
    W_CO  = max(len(s["company"]) for s in stats)
    W_ATS = max(len(s["ats"])     for s in stats)
    header = f"  {'Company':<{W_CO}}  {'ATS':<{W_ATS}}  {'Total':>5}  {'Apply':>5}  {'Reject':>6}  {'Pending':>7}"
    print(header)
    print("  " + "-" * (len(header) - 2))
    for s in stats:
        print(
            f"  {s['company']:<{W_CO}}  {s['ats']:<{W_ATS}}"
            f"  {s['total']:>5}  {s['to_apply']:>5}  {s['rejected']:>6}  {s['pending']:>7}"
        )


def cmd_clear(args: argparse.Namespace) -> None:
    from db import count_jobs, init_db
    from pipeline import clear_jobs

    init_db()
    total = count_jobs()
    if total == 0:
        print("Database is already empty.")
        return

    print(f"This will permanently delete all {total} jobs from the database.")
    confirm = input("Type 'yes' to confirm: ")
    if confirm.strip().lower() != "yes":
        print("Aborted.")
        return

    print(f"Deleted {clear_jobs()} jobs.")


def cmd_serve(args: argparse.Namespace) -> None:
    import os
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "dashboard.settings")

    from db import init_db
    init_db()

    from django.core.management import execute_from_command_line
    addr = f"{args.host}:{args.port}"
    print(f"API running at http://{addr}/api/jobs/")
    print(f"Start the React frontend: cd dashboard/frontend && npm install && npm run dev")
    execute_from_command_line(["manage.py", "runserver", addr, "--noreload"])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="job-bot",
        description="Discover, evaluate, tailor, and apply to jobs.",
    )
    parser.add_argument(
        "--log", "-l",
        default="e",
        metavar="LEVEL",
        help="Log level: d=debug  i=info  w=warn  e=error  (default: e, errors only)",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    detect_p = sub.add_parser("detect", help="Test ATS configs in sources.yaml and suggest fixes for broken ones")
    detect_p.add_argument("--company", default=None, metavar="NAME",
                          help="Test only companies whose name contains this string")

    discover_p = sub.add_parser("discover", help="Pull new jobs from ATS sources into the DB")
    discover_p.add_argument("--company", default=None, metavar="NAME",
                            help="Comma-separated company name substrings to scrape (case-insensitive)")

    evaluate_p = sub.add_parser("evaluate", help="Score new jobs against resume")
    evaluate_p.add_argument("--company", default=None, metavar="NAMES",
                            help="Comma-separated company name substrings (case-insensitive)")
    evaluate_p.add_argument("--days", type=int, default=None, metavar="N",
                            help="Only jobs added within the last N days")
    evaluate_p.add_argument("--location", default=None, metavar="LOCS",
                            help="Comma-separated location substrings to include (case-insensitive)")
    evaluate_p.add_argument("--id", default=None, metavar="JOB_ID",
                            help="Evaluate a single job by its ID (regardless of status)")

    regate_p = sub.add_parser(
        "regate",
        help="Re-apply the current location/seniority filters to jobs already in the DB (dry run by default)",
    )
    regate_p.add_argument("--apply", action="store_true",
                          help="Mark failing jobs should_not_apply (backs up the DB first)")

    tailor_p = sub.add_parser("tailor", help="Generate tailored resume PDFs for good-fit jobs")
    tailor_p.add_argument(
        "--review",
        action="store_true",
        help="Pause for manual approval before saving each tailored resume and cover letter",
    )

    apply_p = sub.add_parser("apply", help="Auto-apply to tailored jobs")
    apply_p.add_argument(
        "--submit",
        action="store_true",
        help="Actually submit (default: dry-run only)",
    )
    apply_p.add_argument("--ats", default=None, help="Limit to one ATS platform")

    status_p = sub.add_parser("status", help="Show counts by status")
    status_p.add_argument(
        "--companies",
        action="store_true",
        help="Also show a per-company breakdown of jobs scraped",
    )

    sub.add_parser("clear", help="Delete all jobs from the database (prompts for confirmation)")

    serve_p = sub.add_parser("serve", help="Start the Django API server for the dashboard")
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    serve_p.add_argument("--port", default=8000, type=int, help="Bind port (default: 8000)")

    report_p = sub.add_parser("report", help="Show evaluated jobs ranked by fit score")
    report_p.add_argument(
        "--status",
        default=None,
        help="Filter by status (e.g. should_apply, should_not_apply, tailored)",
    )
    report_p.add_argument(
        "--output",
        default=None,
        metavar="FILE",
        help="Save as CSV instead of printing (e.g. --output results.csv)",
    )

    return parser


_LOG_LEVELS: dict[str, int] = {
    "d": logging.DEBUG,
    "i": logging.INFO,
    "w": logging.WARNING,
    "e": logging.ERROR,
    "c": logging.CRITICAL,
}


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    level = _LOG_LEVELS.get(args.log.lower(), logging.INFO)
    fmt = "%(levelname)s [%(name)s] %(message)s" if level == logging.DEBUG else "%(levelname)s %(message)s"
    logging.basicConfig(format=fmt, level=level)

    commands = {
        "detect": cmd_detect,
        "discover": cmd_discover,
        "evaluate": cmd_evaluate,
        "tailor": cmd_tailor,
        "apply": cmd_apply,
        "clear": cmd_clear,
        "regate": cmd_regate,
        "serve": cmd_serve,
        "status": cmd_status,
        "report": cmd_report,
    }
    commands[args.command](args)


if __name__ == "__main__":
    main()
