"""
Lightweight company-name canonicalization.

The gap this closes: three ingestion sources name the same company
differently. Greenhouse/Lever fetchers used to store the raw board *slug*
("snowflakecomputing", "scaleai") as the company name -- not even a real
display name. WARN CSV exports carry full legal names ("Meta Platforms,
Inc.", "Cisco Systems"). GDELT matching uses short display names ("Meta",
"Cisco") from LAYOFF_WATCH_COMPANIES. Without normalization, `/api/companies`
would treat "snowflakecomputing", "Meta Platforms, Inc.", and "Meta" as three
(or more) unrelated companies instead of recognizing overlap.

This is intentionally a heuristic, not a real entity-resolution system: it
strips common corporate suffixes and known slug artifacts, nothing more. A
company whose real short name legitimately ends in one of these words (rare,
but possible) would get over-stripped. Good enough for a pet project; a
proper fix would be a company alias/canonical-ID table once this needs to
be authoritative.
"""
import re

# Order matters: longer/more specific phrases first, so "Inc." doesn't get
# stripped before ", Inc." is tried as a whole (avoids a dangling comma).
_SUFFIXES = [
    "incorporated", "corporation", "technologies", "enterprises",
    "holdings", "platforms", "solutions", "systems", "company",
    "group", "corp.", "corp", "inc.", "inc", "llc", "ltd.", "ltd", "co.",
]

_SUFFIX_PATTERN = re.compile(
    r"[,\s]+(?:" + "|".join(re.escape(s) for s in _SUFFIXES) + r")\.?\s*$",
    re.IGNORECASE,
)


def canonicalize_company(raw: str, max_strips: int = 3) -> str:
    """
    "Meta Platforms, Inc."  -> "Meta"
    "Cisco Systems"         -> "Cisco"
    "Intel Corporation"     -> "Intel"
    "Salesforce, Inc."      -> "Salesforce"
    "Anthropic"             -> "Anthropic"   (no-op, nothing to strip)

    Strips at most `max_strips` trailing suffixes (handles compound cases
    like "Meta Platforms, Inc." needing two passes: ", Inc." then
    " Platforms") without looping forever on a name that just happens to be
    short after one pass.
    """
    if not raw:
        return raw
    name = raw.strip()
    for _ in range(max_strips):
        stripped = _SUFFIX_PATTERN.sub("", name).strip()
        if stripped == name or not stripped:
            break
        name = stripped
    return name
