"""
Verifies company-name canonicalization against realistic examples pulled
from actual WARN filing / news naming conventions.

Run:
    python tests/test_canonical.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.canonical import canonicalize_company

CASES = [
    ("Meta Platforms, Inc.", "Meta"),
    ("Cisco Systems", "Cisco"),
    ("Cisco Systems, Inc.", "Cisco"),
    ("Intel Corporation", "Intel"),
    ("Salesforce, Inc.", "Salesforce"),
    ("Dell Technologies", "Dell"),
    ("PayPal Holdings", "PayPal"),
    ("IBM", "IBM"),                      # no suffix, unchanged
    ("Anthropic", "Anthropic"),          # no suffix, unchanged
    ("Palantir Technologies Inc.", "Palantir"),
    ("Wayfair LLC", "Wayfair"),
    ("Booking.com", "Booking.com"),      # not a corporate-suffix case, should not be mangled
]


def test_known_suffix_variants_canonicalize_correctly():
    failures = []
    for raw, expected in CASES:
        actual = canonicalize_company(raw)
        if actual != expected:
            failures.append(f"canonicalize_company({raw!r}) = {actual!r}, expected {expected!r}")
    assert not failures, "\n" + "\n".join(failures)


def test_empty_and_none_safe():
    assert canonicalize_company("") == ""
    assert canonicalize_company(None) is None


def test_idempotent():
    # canonicalizing an already-canonical name should be a no-op
    for _, expected in CASES:
        assert canonicalize_company(expected) == expected


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"PASS: {t.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"FAIL: {t.__name__}: {e}")
    if failures:
        print(f"\n{failures} test(s) failed")
        sys.exit(1)
    print(f"\nAll {len(tests)} tests passed")
