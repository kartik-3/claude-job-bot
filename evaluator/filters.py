"""Cheap pre-filters applied before any LLM call.

Used by both cmd_discover (scrape-time) and run_evaluation (eval-time) so
irrelevant jobs are dropped as early as possible.
"""

from __future__ import annotations

import re


def _tokens(text: str) -> set[str]:
    """Lowercase word tokens extracted via regex (handles punctuation cleanly)."""
    return set(re.findall(r'\b\w+\b', text.lower()))


# Location words that describe the work arrangement, not the place.
_REMOTE_BOILERPLATE = {"remote", "hybrid", "flexible", "fully", "wfh", "work", "from", "home", "or", "based", "only"}

# Remote-region words that plausibly include any country.
_GLOBAL_REMOTE_TOKENS = {"worldwide", "global", "globally", "anywhere", "international"}


def _mentions_india_city(loc: str, prefs) -> bool:
    """True if `loc` (lowercased) names an India city/country as a whole word.

    Word-boundary match, so "india" does not match "Indiana".
    """
    return any(re.search(r"\b" + re.escape(city) + r"\b", loc) for city in prefs.india_cities)


def _remote_location_passes(loc: str, prefs) -> bool:
    """Gate for remote jobs when prefs.remote_countries is set.

    A remote job passes only if its location is globally remote (bare
    "Remote", "Remote - Worldwide", …) or names one of the allowed
    countries/regions. "Remote - USA" fails for remote_countries=[India].
    """
    if not prefs.remote_countries:
        return True  # feature disabled — any remote location is fine
    loc_tokens = _tokens(loc)
    place_tokens = loc_tokens - _REMOTE_BOILERPLATE
    if not place_tokens or place_tokens & _GLOBAL_REMOTE_TOKENS:
        return True
    for country in prefs.remote_countries:
        country_lower = country.lower()
        # "india" matches known India cities too ("Remote - Bengaluru")
        if country_lower == "india" and _mentions_india_city(loc, prefs):
            return True
        country_tokens = _tokens(country)
        if country_tokens and country_tokens.issubset(loc_tokens):
            return True
    return False


def _location_passes(job: dict, prefs) -> bool:
    loc = (job.get("location") or "").lower()
    if prefs.remote_ok and job.get("remote"):
        # Decisive for remote jobs: a bare "Remote" entry in prefs.locations
        # must not rescue a remote-only-elsewhere job. Multi-location strings
        # naming an allowed country still pass inside the gate.
        return _remote_location_passes(loc, prefs)
    if not loc:
        return True  # unknown location — let LLM decide
    loc_tokens = _tokens(loc)
    for pref_loc in prefs.locations:
        pref_lower = pref_loc.lower()
        if pref_lower == "remote" and "remote" in loc_tokens:
            # Same country gate as flagged-remote jobs: the bare "Remote" pref must
            # not let "Remote - Canada" through when the scraper didn't set remote=True.
            if _remote_location_passes(loc, prefs):
                return True
            continue
        # "india" pref matches any known India city even when country isn't in location string
        if pref_lower == "india" and _mentions_india_city(loc, prefs):
            return True
        # All pref tokens must appear in loc tokens (word-level, not character-level)
        pref_tokens = _tokens(pref_loc)
        if pref_tokens and pref_tokens.issubset(loc_tokens):
            return True
    return False


def _role_relevant(title: str, prefs) -> bool:
    """True if every word token in at least one target_role appears in the title.

    "Software Engineer" matches "Senior Software Engineer" ✓
    "Software Engineer" does NOT match "Security Engineer" ✗
    Empty target_roles → all titles pass.
    """
    if not prefs.target_roles:
        return True
    title_tokens = _tokens(title)
    for role in prefs.target_roles:
        role_tokens = _tokens(role)
        if role_tokens and role_tokens.issubset(title_tokens):
            return True
    return False


def keyword_matches(description: str | None, prefs) -> bool:
    """True if description matches at least one tech_keyword pattern.

    Keywords are treated as regex patterns (case-insensitive); plain strings
    work as before. Use patterns like 'react(js)?' or 'node\\.?js' for
    variations. Falls back to literal substring if the pattern is invalid.

    Always True when tech_keywords is empty or description is absent.
    """
    if not prefs.tech_keywords or not description:
        return True
    for kw in prefs.tech_keywords:
        try:
            if re.search(kw, description, re.IGNORECASE):
                return True
        except re.error:
            if kw.lower() in description.lower():
                return True
    return False


def hard_gate(job: dict, prefs) -> tuple[bool, str]:
    """Return (passes, reason). passes=False means skip this job entirely."""
    title = job.get("title", "")
    title_lower = title.lower()

    title_tokens = _tokens(title)

    for excluded in prefs.excluded_titles:
        if _tokens(excluded).issubset(title_tokens):
            return False, f"excluded title: {excluded}"

    # Seniority is a global gate — runs before role relevance so titles like
    # "Staff Engineer" or "VP Engineering" are caught here, not misclassified
    # as "irrelevant role".
    for token in prefs.over_seniority_tokens:
        if re.search(r'\b' + re.escape(token.strip()) + r'\b', title_lower):
            return False, f"seniority too high: matched '{token}' in title"

    if prefs.seniority.min.lower() not in ("junior",):
        for token in prefs.under_seniority_tokens:
            if re.search(r'\b' + re.escape(token.strip()) + r'\b', title_lower):
                return False, f"seniority too low: matched '{token}' in title"

    if not _role_relevant(title, prefs):
        return False, f"title not relevant to target roles: {title}"

    if not _location_passes(job, prefs):
        return False, f"location mismatch: {job.get('location', 'unknown')}"

    return True, ""
