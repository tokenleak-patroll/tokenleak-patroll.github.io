"""Zero-trust local PII redactor + traffic histogram extractor.

Runs entirely on the client's machine (stdlib only, no network):

    python3 -m tokenleak_lab.sanitizer --in traces.jsonl --out sanitized.jsonl \
        --histogram traffic_histogram.json --redact-terms "Acme Corp,홍길동"

Every sensitive value is replaced with a *deterministic, consistent* pseudonym
(``[EMAIL_1]``, ``[PHONE_2]``, ``[API_KEY_1]`` ...): the same raw value always
maps to the same placeholder within one run, so conversation structure,
duplicate detection and approximate prompt length survive redaction.

Structural fields (timestamps, ids, endpoint names, numeric token counts) are
never rewritten, so the TTL simulator can replay the exact traffic pattern.
"""

import argparse
import json
import re
import sys
from collections import OrderedDict

# --------------------------------------------------------------------------- #
# Detection patterns. Order matters: more specific patterns run first so that
# e.g. an Anthropic key is never half-matched by the generic ``sk-`` rule.
# --------------------------------------------------------------------------- #

_API_KEY_PATTERNS = [
    r"sk-ant-[A-Za-z0-9_\-]{10,}",
    r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{16,}",
    r"gh[pousr]_[A-Za-z0-9]{20,}",
    r"github_pat_[A-Za-z0-9_]{20,}",
    r"AKIA[0-9A-Z]{16}",
    r"xox[baprs]-[A-Za-z0-9\-]{10,}",
    r"AIza[0-9A-Za-z_\-]{35}",
]

API_KEY_RE = re.compile(r"(?<![A-Za-z0-9_\-])(?:" + "|".join(_API_KEY_PATTERNS) + r")")
BEARER_RE = re.compile(r"(\bBearer\s+)([A-Za-z0-9\-._~+/]{8,}=*)", re.IGNORECASE)
EMAIL_RE = re.compile(r"(?<![\w.+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}(?![\w])")
# Korean resident registration number: YYMMDD-GNNNNNN (gender digit 1-4).
RRN_RE = re.compile(r"(?<!\d)\d{6}-[1-4]\d{6}(?!\d)")
# 16-digit cards written in 4-4-4-4 groups (dash or space), always redacted.
CARD_GROUPED_RE = re.compile(r"(?<!\d)\d{4}([- ])\d{4}\1\d{4}\1\d{4}(?!\d)")
# Contiguous 13-19 digit runs, redacted only if Luhn-valid.
CARD_PLAIN_RE = re.compile(r"(?<!\d)\d{13,19}(?!\d)")
KR_MOBILE_RE = re.compile(r"(?<!\d)01[016789]-?\d{3,4}-?\d{4}(?!\d)")
GLOBAL_PHONE_RE = re.compile(
    r"(?<![\w+])(?:"
    r"\+\d{1,3}[ \-.]?(?:\(\d{1,4}\)[ \-.]?)?\d{1,4}(?:[ \-.]?\d{2,4}){1,4}"  # +82 2 1234 5678
    r"|\(\d{3}\)\s?\d{3}[\-.]\d{4}"                                        # (415) 555-0100
    r"|(?<!\d)\d{3}[\-.]\d{3}[\-.]\d{4}"                                   # 415-555-0100
    r"|(?<!\d)0\d{1,2}-\d{3,4}-\d{4}"                                      # 02-123-4567 (KR landline)
    r")(?!\d)"
)
IPV4_RE = re.compile(
    r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\d.])"
)

#: Keys whose values describe trace *structure* and must survive untouched.
DEFAULT_SKIP_KEYS = frozenset({
    "trace_id", "id", "timestamp", "ts", "created_at", "endpoint", "route", "model",
    "provider", "lang", "duplicate_of", "category", "categories", "tier",
})

TIMESTAMP_KEYS = ("timestamp", "ts", "created_at", "time")
ENDPOINT_KEYS = ("endpoint", "route", "name")


def luhn_valid(digits):
    """Return True if a digit string passes the Luhn checksum."""
    digits = re.sub(r"\D", "", digits)
    if len(digits) < 12:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


class Sanitizer:
    """Stateful, deterministic pseudonymizer.

    The mapping ``(category, raw value) -> placeholder`` persists for the life
    of the instance, so the same e-mail across 200 traces becomes the same
    ``[EMAIL_1]`` everywhere.
    """

    def __init__(self, redact_terms=None, skip_keys=DEFAULT_SKIP_KEYS):
        self.skip_keys = frozenset(skip_keys or ())
        self._maps = {}
        self.counts = OrderedDict()
        terms = sorted({t.strip() for t in (redact_terms or []) if t and t.strip()}, key=len, reverse=True)
        self._terms_re = (
            re.compile("|".join(re.escape(t) for t in terms), re.IGNORECASE) if terms else None
        )

    # ------------------------------------------------------------------ core
    def _placeholder(self, category, raw):
        key = raw.lower() if category in ("EMAIL", "TERM") else re.sub(r"[\s\-.()]", "", raw)
        table = self._maps.setdefault(category, OrderedDict())
        if key not in table:
            table[key] = "[%s_%d]" % (category, len(table) + 1)
        self.counts[category] = self.counts.get(category, 0) + 1
        return table[key]

    def _sub(self, regex, category, text, validator=None):
        def repl(m):
            raw = m.group(0)
            if validator is not None and not validator(raw):
                return raw
            return self._placeholder(category, raw)
        return regex.sub(repl, text)

    def sanitize_text(self, text):
        """Redact a single string. Placeholders are never re-matched."""
        if not isinstance(text, str) or not text:
            return text
        out = text
        out = BEARER_RE.sub(lambda m: m.group(1) + self._placeholder("API_KEY", m.group(2)), out)
        out = self._sub(API_KEY_RE, "API_KEY", out)
        out = self._sub(EMAIL_RE, "EMAIL", out)
        out = self._sub(RRN_RE, "RRN", out)
        out = self._sub(CARD_GROUPED_RE, "CARD", out)
        out = self._sub(CARD_PLAIN_RE, "CARD", out, validator=luhn_valid)
        out = self._sub(KR_MOBILE_RE, "PHONE", out)
        out = self._sub(GLOBAL_PHONE_RE, "PHONE", out)
        out = self._sub(IPV4_RE, "IP", out)
        if self._terms_re is not None:
            out = self._sub(self._terms_re, "TERM", out)
        return out

    def sanitize_obj(self, obj, _key=None):
        """Recursively redact every string value in a JSON-like object."""
        if _key is not None and _key in self.skip_keys:
            return obj
        if isinstance(obj, str):
            return self.sanitize_text(obj)
        if isinstance(obj, list):
            return [self.sanitize_obj(v) for v in obj]
        if isinstance(obj, dict):
            return OrderedDict((k, self.sanitize_obj(v, _key=k)) for k, v in obj.items())
        return obj

    def summary(self):
        return {
            "redactions_by_category": dict(self.counts),
            "unique_entities_by_category": {k: len(v) for k, v in self._maps.items()},
        }


# --------------------------------------------------------------------------- #
# Traffic histogram
# --------------------------------------------------------------------------- #

def parse_timestamp(value):
    """Return epoch seconds (float) from epoch s/ms numbers or ISO-8601 strings."""
    from datetime import datetime, timezone

    if value is None:
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return v / 1000.0 if v > 1e11 else v
    s = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return parse_timestamp(float(s))
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def percentile(values, q):
    """Linear-interpolated percentile (numpy default method), q in [0, 100]."""
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return float(xs[0])
    pos = (len(xs) - 1) * (q / 100.0)
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return float(xs[lo] + (xs[hi] - xs[lo]) * (pos - lo))


def _first(rec, keys, default=None):
    for k in keys:
        if k in rec and rec[k] not in (None, ""):
            return rec[k]
    return default


def traffic_histogram(records):
    """Per-endpoint request count + inter-arrival distribution for TTL replay."""
    by_ep = OrderedDict()
    for rec in records:
        ts = parse_timestamp(_first(rec, TIMESTAMP_KEYS))
        if ts is None:
            continue
        ep = str(_first(rec, ENDPOINT_KEYS, "default"))
        by_ep.setdefault(ep, []).append(ts)

    out = OrderedDict()
    for ep, stamps in by_ep.items():
        stamps.sort()
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        n_gaps = len(gaps)
        out[ep] = OrderedDict([
            ("request_count", len(stamps)),
            ("window_start", stamps[0]),
            ("window_end", stamps[-1]),
            ("window_seconds", stamps[-1] - stamps[0]),
            ("inter_arrival_seconds", OrderedDict([
                ("count", n_gaps),
                ("min", min(gaps) if gaps else None),
                ("mean", (sum(gaps) / n_gaps) if gaps else None),
                ("p50", percentile(gaps, 50)),
                ("p90", percentile(gaps, 90)),
                ("max", max(gaps) if gaps else None),
                ("pct_gaps_le_5m", round(100.0 * sum(g <= 300 for g in gaps) / n_gaps, 2) if gaps else None),
                ("pct_gaps_le_60m", round(100.0 * sum(g <= 3600 for g in gaps) / n_gaps, 2) if gaps else None),
            ])),
            ("timestamps", stamps),
        ])
    return out


# --------------------------------------------------------------------------- #
# File helpers + CLI
# --------------------------------------------------------------------------- #

def read_jsonl(path):
    rows = []
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line, object_pairs_hook=OrderedDict))
            except ValueError as exc:
                raise ValueError("%s:%d: invalid JSON (%s)" % (path, lineno, exc))
    return rows


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def sanitize_records(records, redact_terms=None):
    """Return (sanitized_records, histogram, summary)."""
    s = Sanitizer(redact_terms=redact_terms)
    clean = [s.sanitize_obj(r) for r in records]
    return clean, traffic_histogram(clean), s.summary()


def _split_terms(value):
    return [t for t in (value or "").split(",") if t.strip()]


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="tokenleak_lab.sanitizer",
        description="Zero-trust local PII redactor. Nothing leaves this machine.",
    )
    p.add_argument("--in", dest="inp", required=True, help="raw traces .jsonl")
    p.add_argument("--out", required=True, help="sanitized traces .jsonl")
    p.add_argument("--histogram", default="traffic_histogram.json", help="traffic histogram output .json")
    p.add_argument("--redact-terms", default="", help="comma-separated custom terms (company/customer names)")
    p.add_argument("--redact-terms-file", default=None, help="file with one custom term per line")
    args = p.parse_args(argv)

    terms = _split_terms(args.redact_terms)
    if args.redact_terms_file:
        with open(args.redact_terms_file, encoding="utf-8") as fh:
            terms += [ln.strip() for ln in fh if ln.strip()]

    records = read_jsonl(args.inp)
    clean, hist, summary = sanitize_records(records, terms)
    write_jsonl(args.out, clean)
    with open(args.histogram, "w", encoding="utf-8") as fh:
        json.dump(hist, fh, ensure_ascii=False, indent=2)

    sys.stderr.write(
        "sanitized %d traces -> %s | histogram (%d endpoints) -> %s\nredactions: %s\n"
        % (len(clean), args.out, len(hist), args.histogram, json.dumps(summary["redactions_by_category"]))
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
