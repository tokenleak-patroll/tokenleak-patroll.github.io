"""CLI entrypoint for TokenLeak Guard (table, JSON, and GitHub PR Comment outputs)."""

import argparse
import json
import sys
from typing import List, Optional

from .rules import RULES, SEVERITY_RANK, Finding
from .scanner import iter_target_files, scan_path


def format_table(findings: List[Finding], scanned_files: int, lang: str = "en") -> str:
    if not findings:
        return (
            f"TokenLeak Guard: 0 token leaks found across {scanned_files} file(s)."
            if lang == "en"
            else f"TokenLeak Guard: {scanned_files}개 파일 검사 완료 — 탐지된 토큰 누수 0건."
        )
    lines = [
        f"TokenLeak Guard — {len(findings)} finding(s) across {scanned_files} file(s)",
        "-" * 88,
    ]
    total_usd = 0.0
    for f in findings:
        rule = RULES[f.rule_code]
        title = rule.title_ko if lang == "ko" else rule.title_en
        detail = f.detail_ko if lang == "ko" else f.detail_en
        fix = rule.fix_ko if lang == "ko" else rule.fix_en
        total_usd += f.est_monthly_usd
        lines.append(f"[{f.severity.upper():6}] {f.rule_code}  {f.file}:{f.line}  ({f.symbol})")
        lines.append(f"         {title}")
        lines.append(f"         {detail}")
        if f.est_monthly_usd > 0:
            lines.append(f"         Est. modeled impact: ~${f.est_monthly_usd:,.2f}/mo")
        lines.append(f"         Fix: {fix}")
    lines.append("-" * 88)
    lines.append(f"Total modeled upper-bound exposure (non-deduplicated): ~${total_usd:,.2f}/mo")
    return "\n".join(lines)


def format_github_pr(findings: List[Finding], scanned_files: int, monthly_calls: int, lang: str = "en") -> str:
    if not findings:
        return (
            "<!-- tokenleak-guard -->\n"
            f"### TokenLeak Guard — Passed (`0` leaks across `{scanned_files}` files)\n\n"
            "No prompt-cache busters, N+1 LLM loops, unbounded agent loops, or missing token caps detected."
        )
    high = sum(1 for f in findings if f.severity == "high")
    med = sum(1 for f in findings if f.severity == "medium")
    low = sum(1 for f in findings if f.severity == "low")
    total_usd = sum(f.est_monthly_usd for f in findings)
    header = (
        f"### TokenLeak Guard — `{len(findings)}` LLM Cost Leak(s) Detected"
        if lang == "en"
        else f"### TokenLeak Guard — LLM 비용 누수 `{len(findings)}`건 탐지"
    )
    rows = [
        "<!-- tokenleak-guard -->",
        header,
        "",
        f"Scanned `{scanned_files}` file(s) · Modeled at `{monthly_calls:,}` calls/mo · "
        f"**HIGH `{high}`** · **MEDIUM `{med}`** · **LOW `{low}`** · "
        f"Est. exposure up to **`~${total_usd:,.0f}/mo`** *(heuristic; verify with 200-trace Pareto Eval)*",
        "",
        "| Severity | Rule | Location | Finding & Recommended Fix |",
        "| --- | --- | --- | --- |",
    ]
    for f in findings:
        rule = RULES[f.rule_code]
        detail = f.detail_ko if lang == "ko" else f.detail_en
        fix = rule.fix_ko if lang == "ko" else rule.fix_en
        sev_badge = {"high": "🔴 HIGH", "medium": "🟠 MED", "low": "🟡 LOW"}[f.severity]
        rows.append(
            f"| {sev_badge} | `{f.rule_code}` | `{f.file}:{f.line}` | {detail}<br>**Fix:** {fix} |"
        )
    rows.extend(
        [
            "",
            "> Powered by [TokenLeak PATROLL](https://tokenleak-patroll.github.io/) — "
            "Run a 100% browser-local billing CSV scan or request a zero-risk 48h 200-trace Pareto audit.",
        ]
    )
    return "\n".join(rows)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tokenleak-guard",
        description="Static AST & structural LLM token-leak detector for Python and TypeScript/JS.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    scan_p = sub.add_parser("scan", help="Scan files or directories for LLM API cost leaks.")
    scan_p.add_argument("paths", nargs="+", help="Files or directories to scan.")
    scan_p.add_argument("--format", choices=["table", "json", "github-pr"], default="table")
    scan_p.add_argument("--lang", choices=["en", "ko"], default="en")
    scan_p.add_argument("--monthly-calls", type=int, default=100_000)
    scan_p.add_argument("--include-tests", action="store_true")
    scan_p.add_argument("--fail-on", choices=["none", "high", "medium", "low"], default="none")

    args = parser.parse_args(argv)
    files = iter_target_files(args.paths, include_tests=args.include_tests)
    findings = scan_path(args.paths, monthly_calls=args.monthly_calls, include_tests=args.include_tests)

    if args.format == "json":
        payload = {
            "scanned_files": len(files),
            "monthly_calls": args.monthly_calls,
            "count": len(findings),
            "findings": [f.to_dict(lang=args.lang) for f in findings],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    elif args.format == "github-pr":
        print(format_github_pr(findings, len(files), args.monthly_calls, lang=args.lang))
    else:
        print(format_table(findings, len(files), lang=args.lang))

    if args.fail_on != "none":
        threshold = SEVERITY_RANK[args.fail_on]
        if any(SEVERITY_RANK[f.severity] >= threshold for f in findings):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
