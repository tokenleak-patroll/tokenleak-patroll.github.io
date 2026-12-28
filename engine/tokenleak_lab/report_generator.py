"""Interactive CTO Pareto Report generator (single self-contained HTML, zero CDN).

    python3 report_generator.py                       # sample -> ../../web/pareto-report.html
    python3 -m tokenleak_lab.report_generator --traces sanitized.jsonl --out pareto-report.html

Pipeline: read traces -> zero-trust sanitize (idempotent on already-sanitized
data) -> traffic histogram -> 4-Gate Pareto engine -> embed compact JSON + inline
CSS/JS into one HTML file. No network access, no external fonts/scripts/images.
"""

import argparse
import json
import os
import sys
from collections import OrderedDict

try:
    from . import pareto_engine
    from .sanitizer import read_jsonl, sanitize_records
except ImportError:  # executed as a plain script: python3 report_generator.py
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from tokenleak_lab import pareto_engine  # noqa: E402
    from tokenleak_lab.sanitizer import read_jsonl, sanitize_records  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TRACES = os.path.join(HERE, "sample_traces.jsonl")
DEFAULT_OUT = os.path.normpath(os.path.join(HERE, "..", "..", "web", "pareto-report.html"))

FOOTER_TEXT = "와이엘디에이치 (488-13-02187) · developer.ohead@gmail.com"

ENDPOINT_LABELS = {
    "support_agent": {"ko": "고빈도 고객지원 에이전트", "en": "High-frequency Support Agent"},
    "nightly_report": {"ko": "저빈도 야간 리포트", "en": "Low-frequency Nightly Report"},
    "rag_search": {"ko": "RAG 문서 검색", "en": "RAG Doc Search"},
}
TTL_CARD_ENDPOINTS = ("support_agent", "nightly_report")


def _r(v, nd):
    return None if v is None else round(float(v), nd)


def _pretty(text):
    obj = pareto_engine.parse_json_output(text)
    if isinstance(obj, (dict, list)):
        return json.dumps(obj, ensure_ascii=False, indent=2)
    return text or ""


def _trace_side(per, output):
    return OrderedDict([
        ("output", _pretty(output)),
        ("in", per["input_tokens"]), ("out", per["output_tokens"]),
        ("cost", _r(per["cost_usd"], 6)), ("latency", _r(per["latency_ms"], 0)),
        ("route", per["route"]), ("served_by", per["served_by"]),
        ("verdicts", list(per["verdicts"])),
    ])


def build_payload(result, traces, histogram):
    """Reduce engine output to the compact JSON the HTML needs."""
    recipes = []
    for r in result["recipes"]:
        m = r["metrics"]
        recipes.append(OrderedDict([
            ("id", r["id"]), ("tier", r["tier"]), ("short", r["short"]), ("name", r["name"]), ("desc", r["desc"]),
            ("status", r["status"]), ("role", r.get("winner_role")), ("frontier", r.get("on_frontier", False)),
            ("failed", r.get("failed_gates", [])),
            ("m", OrderedDict([
                ("cpk", _r(m["cpk_usd"], 2)), ("sav", _r(m["cpk_savings_pct"], 1)),
                ("parity", _r(m["quality_parity_pct"], 1)), ("parity2", _r(m["quality_parity_pct"], 2)),
                ("schema", _r(m["schema_valid_pct"], 1)), ("schema2", _r(m["schema_valid_pct"], 2)),
                ("p50", _r(m["p50_latency_ms"], 0)), ("p95", _r(m["p95_latency_ms"], 0)),
                ("p95d", _r(m["p95_latency_delta_pct"], 1)),
                ("monthly", _r(m["monthly_cost_usd"], 0)), ("monthly_sav", _r(m["monthly_savings_usd"], 0)),
                ("judg", m["judgments"]), ("routes", m["route_mix"]), ("hit", _r(m["cache_hit_rate_pct"], 1)),
                ("bd", OrderedDict((k, _r(v, 3)) for k, v in m["cost_breakdown_per_1k"].items())),
            ])),
            ("gates", OrderedDict((k, OrderedDict([("v", _r(g["value"], 2)), ("t", g["threshold"]), ("op", g["op"]),
                                                   ("ok", g["passed"])])) for k, g in r["gates"].items())),
        ]))

    ttl = []
    for ep in TTL_CARD_ENDPOINTS:
        t = result["ttl_analysis"].get(ep)
        if not t:
            continue
        h = histogram.get(ep, {}).get("inter_arrival_seconds", {})
        ttl.append(OrderedDict([
            ("ep", ep), ("label", ENDPOINT_LABELS.get(ep, {"ko": ep, "en": ep})),
            ("requests", t["requests"]), ("static", t["static_prefix_tokens"]),
            ("dyn", _r(t["mean_dynamic_tokens"], 0)),
            ("p50", _r(h.get("p50"), 0)), ("p90", _r(h.get("p90"), 0)),
            ("pct5", h.get("pct_gaps_le_5m")), ("pct60", h.get("pct_gaps_le_60m")),
            ("policies", [OrderedDict([("id", pid), ("cpk", _r(p["cost_per_1k_usd"], 2)),
                                       ("delta", _r(p["delta_vs_no_cache_pct"], 1)), ("hit", p["hit_rate_pct"]),
                                       ("writes", p["cache_writes"]), ("neg", p["negative_roi"])])
                          for pid, p in t["policies"].items()]),
            ("recommended", t["recommended_policy"]), ("warnings", t["warnings"]),
        ]))

    by_id = {r["id"]: {p["trace_id"]: p for p in r["per_trace"]} for r in result["recipes"]}
    win_id = result["recommended"]
    shows = []
    for t in traces:
        sc = t.get("showcase")
        if not sc or not win_id:
            continue
        tid = t["trace_id"]
        base = _trace_side(by_id["baseline"][tid], t.get("output"))
        win = _trace_side(by_id[win_id][tid], sc.get("winner_output"))
        naive = _trace_side(by_id["t4_naive_swap"][tid], sc.get("naive_output")) if "t4_naive_swap" in by_id else None
        tags = []
        if pareto_engine.normalize_text(base["output"]) != pareto_engine.normalize_text(win["output"]):
            tags.append("changed")
        if win["route"] == "budget":
            tags.append("small")
        if win["route"] == "escalated":
            tags.append("escalated")
        if naive and naive["verdicts"].count("loss") >= 2:
            tags.append("naive_failed")
        shows.append(OrderedDict([
            ("id", tid), ("title", sc["title"]), ("endpoint", t["endpoint"]), ("lang", t.get("lang")),
            ("complexity", t.get("complexity")), ("input", t.get("input", "")),
            ("baseline", base), ("winner", win), ("naive", naive),
            ("rationale", sc.get("rationale")), ("naive_rationale", sc.get("naive_rationale")), ("tags", tags),
        ]))

    wl = result["workload"]
    return OrderedDict([
        ("meta", OrderedDict([("generated_at", result["generated_at"]), ("mode", result["label"]),
                              ("traces", wl.get("traces")), ("monthly_requests", wl.get("monthly_requests")),
                              ("gates", result["gates"]), ("winner_recipe", win_id)])),
        ("tiers", {str(k): v for k, v in pareto_engine.TIER_LABELS.items()}),
        ("recipes", recipes), ("winners", result["winners"]), ("recommended", win_id),
        ("frontier", result["pareto_frontier"]), ("ttl", ttl), ("traces", shows),
    ])


def render_html(payload):
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return (HTML_TEMPLATE.replace("__DATA__", data).replace("__FOOTER__", FOOTER_HTML)
            .replace("__GENERATED__", payload["meta"]["generated_at"][:10]))


def generate(traces_path=DEFAULT_TRACES, out_path=DEFAULT_OUT, mode="simulate", monthly_requests=400000,
             redact_terms=None, limit=None):
    raw = read_jsonl(traces_path)
    clean, histogram, _summary = sanitize_records(raw, redact_terms)
    clean = [dict(r) for r in clean]
    result = pareto_engine.run(clean, mode=mode, workload={"monthly_requests": monthly_requests}, limit=limit)
    payload = build_payload(result, clean, histogram)
    html = render_html(payload)
    out_dir = os.path.dirname(os.path.abspath(out_path))
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(html)
    return out_path, result, payload


FOOTER_HTML = ('<footer class="site-foot"><span>와이엘디에이치 (488-13-02187)</span><span aria-hidden="true">·</span>'
               '<a href="mailto:developer.ohead@gmail.com">developer.ohead@gmail.com</a></footer>')

HTML_TEMPLATE = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#F8FAFC">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<title>TokenLeak PATROLL — CTO 파레토 리포트</title>
<meta name="description" content="TokenLeak Lab 4-Gate Eval 기반 비용·품질 파레토 리포트 (샘플 데모)">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Cpath fill='%230F2B46' d='M16 0 31 8 16 16 1 8Z M1 13 16 21 31 13V19L16 27 1 19Z'/%3E%3Cpath fill='%23059669' d='M1 21 16 29 31 21V24L16 32 1 24Z'/%3E%3C/svg%3E">
<style>
:root{color-scheme:light;--bg:#F8FAFC;--card:#FFFFFF;--line:#E2E8F0;--line2:#EEF2F6;--ink:#0F172A;--navy:#0F2B46;--muted:#5B6B80;--faint:#94A3B8;
--green:#059669;--green-d:#047857;--mint:#ECFDF5;--amber:#D97706;--amber-d:#B45309;--sand:#FFFBEB;
--mono:"SFMono-Regular",ui-monospace,Menlo,Consolas,"Liberation Mono",monospace;
--sans:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI","Apple SD Gothic Neo","Noto Sans KR","Malgun Gothic",Arial,sans-serif;
font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI","Apple SD Gothic Neo","Noto Sans KR","Malgun Gothic",Arial,sans-serif;
font-size:14px;color:var(--ink);background:var(--bg);font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased;-webkit-text-size-adjust:100%}
*{box-sizing:border-box}
html,body{margin:0;overflow-x:hidden}
body{line-height:1.5;letter-spacing:-.015em;word-break:keep-all;overflow-wrap:anywhere}
h1,h2,h3,h4,p,dl,dd,figure{margin:0}
a{color:inherit}
button{font:inherit;color:inherit;letter-spacing:inherit;background:none;border:0;padding:0;cursor:pointer}
:focus-visible{outline:3px solid #10B98182;outline-offset:2px;border-radius:6px}
.num,.mono,code,pre{font-family:var(--mono);font-variant-numeric:tabular-nums;letter-spacing:-.02em}
.wrap{width:min(1200px,calc(100% - 32px));margin-inline:auto}
.top{background:#fff;border-bottom:1px solid var(--line)}
.top-row{display:flex;align-items:center;gap:16px;min-height:60px}
.logo{display:flex;align-items:center;gap:9px;font-weight:750;color:var(--navy);text-decoration:none;font-size:15px;letter-spacing:-.03em}
.logo svg{width:24px;height:24px}
.logo span{color:var(--green)}
.back{margin-left:auto;display:inline-flex;align-items:center;gap:6px;color:var(--muted);font-size:13px;font-weight:550;text-decoration:none;min-height:34px}
.back:hover{color:var(--green-d)}
.langs{display:flex;padding:3px;border-radius:8px;background:#F1F5F9;border:1px solid var(--line)}
.langs button{font-size:12px;font-weight:650;height:26px;width:37px;color:var(--muted);border-radius:5px}
.langs [aria-pressed=true]{color:var(--navy);background:#fff;box-shadow:0 1px 3px #0F2B4628}
main{padding-block:28px 8px}
.hero{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:20px;align-items:end;margin-bottom:20px}
.eyebrow{font-size:12px;font-weight:650;color:var(--green-d);letter-spacing:.02em;text-transform:uppercase;margin-bottom:6px}
h1{font-size:30px;line-height:1.25;letter-spacing:-.045em;color:var(--navy)}
.sub{color:var(--muted);margin-top:8px;max-width:760px}
.badges{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}
.badge{display:inline-flex;align-items:center;gap:7px;border-radius:999px;padding:5px 11px;font-size:12px;font-weight:600;border:1px solid var(--line);background:#fff;color:var(--navy);max-width:100%}
.badge.demo{background:var(--sand);border-color:#FDE68A;color:#92400E}
.badge.mode{background:#F1F5F9}
.badge svg{width:14px;height:14px;flex:none}
.meta{font-size:12px;color:var(--muted);text-align:right;white-space:nowrap}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px;min-width:0}
.sec{margin-top:20px}
.sec-head{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:6px 16px;margin-bottom:14px}
h2{font-size:18px;letter-spacing:-.035em;color:var(--navy);line-height:1.35}
.hint{font-size:12.5px;color:var(--muted)}
.kpis{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:12px}
.kpi{padding:16px}
.kpi .k{font-size:12px;color:var(--muted);font-weight:550}
.kpi .v{font-family:var(--mono);font-size:24px;font-weight:700;color:var(--navy);margin-top:6px;letter-spacing:-.04em;line-height:1.15}
.kpi .d{font-size:12px;margin-top:4px;color:var(--muted)}
.kpi.hl{border-color:#A7F3D0;background:linear-gradient(180deg,#fff 0,#F6FEFB 100%)}
.kpi.hl .v{color:var(--green-d)}
.good{color:var(--green-d)!important}.bad{color:var(--amber-d)!important}
.winners{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-top:12px}
.win{display:flex;flex-direction:column;gap:6px;text-align:left;padding:16px;border-radius:12px;border:1px solid var(--line);background:#fff;transition:border-color .15s,box-shadow .15s}
.win:hover{border-color:#A0AFBE}
.win.on{border-color:var(--green);box-shadow:0 0 0 3px #05966914}
.win .role{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.03em}
.win .rec{font-size:11px;color:#fff;background:var(--green);border-radius:999px;padding:2px 8px;text-transform:none;letter-spacing:0}
.win .nm{font-weight:650;color:var(--navy)}
.win .nums{display:flex;flex-wrap:wrap;gap:4px 14px;font-family:var(--mono);font-size:13px;color:var(--ink)}
.grid2{display:grid;grid-template-columns:minmax(0,1.7fr) minmax(0,1fr);gap:16px}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12px;color:var(--muted);margin-bottom:8px}
.legend i{display:inline-block;vertical-align:-1px;margin-right:6px}
.lg-base{width:10px;height:10px;background:var(--navy);border-radius:2px}
.lg-pass{width:10px;height:10px;background:var(--green);border-radius:50%}
.lg-fail{width:0;height:0;border-left:6px solid transparent;border-right:6px solid transparent;border-bottom:10px solid var(--amber)}
.lg-front{width:18px;height:0;border-top:2px dashed var(--green)}
.lg-zone{width:14px;height:10px;background:var(--mint);border:1px dashed var(--green)}
.chart{position:relative;width:100%;min-width:0}
.chart svg{display:block;width:100%;height:auto;overflow:visible}
.chart text{font-family:inherit;fill:var(--muted);font-size:11px}
.chart .axis-t{font-size:11.5px;fill:var(--muted);font-weight:550}
.chart .lbl{font-size:11.5px;fill:var(--ink);font-weight:600}
.chart .lbl.dim{fill:var(--muted);font-weight:500}
.chart .zone-t{fill:var(--green-d);font-size:11.5px;font-weight:650}
.chart .dot{cursor:pointer}
.chart .dot:focus{outline:none}
.chart .dot:focus-visible .ring{stroke:#10B981;stroke-width:3}
.tip{position:absolute;pointer-events:none;z-index:5;background:#0F2B46;color:#fff;border-radius:8px;padding:9px 11px;font-size:12px;line-height:1.45;box-shadow:0 8px 24px #0F2B4633;width:max-content;max-width:240px;opacity:0;transform:translateY(4px);transition:opacity .12s,transform .12s}
.tip.on{opacity:1;transform:none}
.tip b{display:block;font-size:12.5px;margin-bottom:2px}
.tip .r{display:flex;justify-content:space-between;gap:14px;font-family:var(--mono)}
.tip .r span:first-child{font-family:inherit;color:#CBD5E1}
.bd-name{font-size:16px;font-weight:700;color:var(--navy);letter-spacing:-.03em;margin-top:6px}
.bd-desc{color:var(--muted);font-size:13px;margin-top:4px}
.pill{display:inline-flex;align-items:center;gap:5px;border-radius:999px;padding:2px 9px;font-size:11.5px;font-weight:700;white-space:nowrap;border:1px solid transparent}
.pill svg{width:12px;height:12px}
.pill.pass{background:var(--mint);color:var(--green-d);border-color:#A7F3D0}
.pill.fail{background:var(--sand);color:var(--amber-d);border-color:#FDE68A}
.pill.ref{background:#F1F5F9;color:var(--navy);border-color:var(--line)}
.pill.role{background:var(--navy);color:#fff}
.tierchip{font-size:11.5px;font-weight:600;color:var(--muted)}
.dl{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px 14px;margin-top:14px}
.dl div{min-width:0}
.dl dt{font-size:11.5px;color:var(--muted)}
.dl dd{font-family:var(--mono);font-weight:650;font-size:14.5px;color:var(--navy)}
.gl{list-style:none;padding:0;margin:14px 0 0;display:grid;gap:6px}
.gl li{display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12.5px;padding:7px 10px;border-radius:8px;background:#F8FAFC;border:1px solid var(--line2)}
.gl li.x{background:var(--sand);border-color:#FDE68A}
.gl .gv{font-family:var(--mono);white-space:nowrap}
.ic{width:14px;height:14px;fill:none;stroke:currentColor;stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round;flex:none}
.stack{display:flex;height:12px;border-radius:4px;overflow:hidden;gap:2px;margin-top:16px;background:#fff}
.stack span{display:block;height:100%;min-width:2px}
.stack-l{list-style:none;padding:0;margin:10px 0 0;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 14px;font-size:12px;color:var(--muted)}
.stack-l li{display:flex;align-items:center;gap:7px;min-width:0}
.stack-l i{width:9px;height:9px;border-radius:2px;flex:none}
.stack-l b{margin-left:auto;font-family:var(--mono);font-weight:600;color:var(--ink)}
.routes{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px}
.routes span{font-size:11.5px;background:#F1F5F9;border-radius:6px;padding:2px 8px;color:var(--navy)}
.cap{font-size:11.5px;color:var(--muted);margin-top:14px;font-weight:600;text-transform:uppercase;letter-spacing:.03em}
table.mx{width:100%;border-collapse:separate;border-spacing:0;font-size:13px}
.mx th{font-size:11.5px;font-weight:650;color:var(--muted);text-align:right;padding:9px 10px;border-bottom:1px solid var(--line);white-space:nowrap}
.mx th:first-child,.mx td:first-child{text-align:left}
.mx td{padding:11px 10px;border-bottom:1px solid var(--line2);text-align:right;vertical-align:middle}
.mx tbody tr{cursor:pointer;transition:background .12s}
.mx tbody tr:hover{background:#F8FAFC}
.mx tbody tr.sel{background:#F0FDF7;box-shadow:inset 3px 0 0 var(--green)}
.mx tbody tr.failrow td:first-child .rn{color:var(--amber-d)}
.mx .rn{font-weight:650;color:var(--navy);display:block}
.mx .rt{font-size:11.5px;color:var(--muted)}
.mx .n{font-family:var(--mono)}
.gates{display:inline-flex;gap:4px}
.g{display:inline-flex;align-items:center;gap:3px;font-size:11px;font-weight:700;padding:2px 6px;border-radius:5px;font-family:var(--mono)}
.g.ok{background:var(--mint);color:var(--green-d)}
.g.no{background:var(--sand);color:var(--amber-d)}
.g .ic{width:11px;height:11px}
.res{display:inline-flex;flex-direction:column;align-items:flex-end;gap:4px}
.ttl{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
.ep h3{font-size:15px;color:var(--navy);letter-spacing:-.03em}
.ep .epid{font-family:var(--mono);font-size:11.5px;color:var(--muted)}
.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:14px 0}
.stats div{background:#F8FAFC;border:1px solid var(--line2);border-radius:8px;padding:8px 10px;min-width:0}
.stats dt{font-size:11px;color:var(--muted)}
.stats dd{font-family:var(--mono);font-weight:650;color:var(--navy)}
.pol{display:grid;grid-template-columns:96px minmax(0,1fr) auto;gap:6px 12px;align-items:center;padding:8px 0;border-top:1px solid var(--line2)}
.pol .pn{font-family:var(--mono);font-size:12px;font-weight:650;color:var(--navy)}
.bar{height:10px;background:#F1F5F9;border-radius:4px;overflow:hidden}
.bar span{display:block;height:100%;border-radius:0 4px 4px 0;background:#94A3B8}
.pol.rec .bar span{background:var(--green)}
.pol.neg .bar span{background:var(--amber)}
.pol .pv{font-family:var(--mono);font-size:12.5px;text-align:right;white-space:nowrap}
.pol .flag{grid-column:1/-1;display:flex;align-items:flex-start;gap:6px;font-size:12px;font-weight:650;border-radius:7px;padding:6px 9px}
.pol.neg .flag{background:var(--sand);color:var(--amber-d)}
.pol.rec .flag{background:var(--mint);color:var(--green-d)}
.verdict{margin-top:12px;padding:10px 12px;border-radius:8px;font-size:13px;font-weight:600}
.verdict.ok{background:var(--mint);color:var(--green-d)}
.verdict.no{background:var(--sand);color:#92400E}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px}
.chip{display:inline-flex;align-items:center;gap:7px;min-height:34px;padding:0 12px;border-radius:8px;border:1px solid #D6DFE9;background:#fff;font-size:12.5px;font-weight:600;color:var(--navy)}
.chip b{font-family:var(--mono);font-size:11.5px;color:var(--muted);font-weight:600}
.chip[aria-pressed=true]{background:var(--navy);border-color:var(--navy);color:#fff}
.chip[aria-pressed=true] b{color:#CBD5E1}
.insp{display:grid;grid-template-columns:300px minmax(0,1fr);gap:16px;align-items:start}
.tlist{list-style:none;margin:0;padding:6px;display:grid;gap:4px;max-height:880px;overflow:auto}
.tlist button{width:100%;text-align:left;padding:10px 12px;border-radius:8px;border:1px solid transparent;display:grid;gap:3px}
.tlist button:hover{background:#F8FAFC}
.tlist button[aria-current=true]{background:#F0FDF7;border-color:#A7F3D0}
.tlist .tt{font-weight:650;font-size:13px;color:var(--navy);line-height:1.35}
.tlist .tm{display:flex;flex-wrap:wrap;gap:4px 8px;font-size:11.5px;color:var(--muted)}
.empty{padding:16px;color:var(--muted);font-size:13px}
.dh{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.dh h3{font-size:16px;color:var(--navy);letter-spacing:-.03em;width:100%}
.tag{font-size:11.5px;font-weight:600;border-radius:6px;padding:2px 8px;background:#F1F5F9;color:var(--navy);font-family:var(--mono)}
.tag.g{background:var(--mint);color:var(--green-d)}
.tag.a{background:var(--sand);color:var(--amber-d)}
.inbox{margin-top:12px;background:#F8FAFC;border:1px solid var(--line2);border-radius:8px;padding:10px 12px;font-size:13px}
.inbox .cap{margin:0 0 4px}
mark.ph{background:#E0E7FF;color:#3730A3;border-radius:4px;padding:0 3px;font-family:var(--mono);font-size:.92em}
.cols{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-top:12px}
.col{border:1px solid var(--line);border-radius:10px;display:flex;flex-direction:column;min-width:0;overflow:hidden}
.col.w{border-color:#A7F3D0}
.col.nv{border-color:#FDE68A}
.col-h{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px;padding:9px 12px;border-bottom:1px solid var(--line2);font-size:12.5px;font-weight:700;color:var(--navy);background:#FBFCFE}
.col.w .col-h{background:#F6FEFB}
.col.nv .col-h{background:#FFFDF5}
.col pre{margin:0;padding:10px 12px;font-size:12px;line-height:1.55;white-space:pre-wrap;word-break:break-word;overflow-wrap:anywhere;flex:1;color:var(--ink)}
.col-f{display:flex;flex-wrap:wrap;gap:4px 12px;padding:8px 12px;border-top:1px solid var(--line2);font-family:var(--mono);font-size:11.5px;color:var(--muted)}
.judge{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-top:12px}
.jb{border-radius:10px;padding:12px;font-size:13px;border:1px solid var(--line2);background:#F8FAFC;min-width:0}
.jb .js{font-family:var(--mono);font-weight:700;font-size:13px}
.jb p{margin-top:4px;color:var(--ink)}
.delta{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:12px}
.delta div{border:1px solid var(--line2);border-radius:8px;padding:8px 10px;min-width:0}
.delta dt{font-size:11px;color:var(--muted)}
.delta dd{font-family:var(--mono);font-weight:700;color:var(--navy)}
.method{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}
.method h3{font-size:14px;color:var(--navy);margin-bottom:6px}
.method ul{margin:0;padding-left:18px;color:var(--muted);font-size:12.5px;display:grid;gap:4px}
.site-foot{display:flex;justify-content:center;flex-wrap:wrap;gap:4px 10px;font-size:13px;color:var(--muted);padding:32px 16px}
.site-foot a{text-decoration:none}
.site-foot a:hover{color:var(--green-d)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
@media (max-width:1100px){.kpis{grid-template-columns:repeat(3,minmax(0,1fr))}.cols{grid-template-columns:minmax(0,1fr)}.method{grid-template-columns:minmax(0,1fr)}}
@media (max-width:900px){.grid2,.ttl,.insp{grid-template-columns:minmax(0,1fr)}.tlist{max-height:none;grid-template-columns:repeat(2,minmax(0,1fr))}
 table.mx thead{display:none}
 table.mx,table.mx tbody,table.mx tr,table.mx td{display:block;width:100%}
 table.mx tr{border:1px solid var(--line);border-radius:10px;margin-bottom:10px;padding:6px 4px}
 table.mx tbody tr.sel{box-shadow:inset 3px 0 0 var(--green)}
 table.mx td{display:flex;justify-content:space-between;align-items:center;gap:12px;border:0;padding:6px 10px;text-align:right}
 table.mx td::before{content:attr(data-l);font-size:11.5px;color:var(--muted);font-weight:600;text-align:left;font-family:var(--sans);letter-spacing:-.015em}
 table.mx td:first-child{display:block;text-align:left;border-bottom:1px solid var(--line2);padding-bottom:8px;margin-bottom:2px}
 table.mx td:first-child::before{content:none}}
@media (max-width:640px){h1{font-size:23px}.hero{grid-template-columns:minmax(0,1fr)}.meta{text-align:left;white-space:normal}
 .kpis{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.kpi{padding:12px}.kpi .v{font-size:19px}
 .winners{grid-template-columns:minmax(0,1fr)}.card{padding:16px}.stats{grid-template-columns:repeat(2,minmax(0,1fr))}
 .pol{grid-template-columns:84px minmax(0,1fr) auto}.tlist{grid-template-columns:minmax(0,1fr)}
 .judge,.delta{grid-template-columns:minmax(0,1fr)}.top-row{gap:10px}.back .bt{display:none}.logo{font-size:14px}
 .badge{border-radius:10px}.dl{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media print{.top,.filters,.langs{display:none}.card{break-inside:avoid}}
</style>
</head>
<body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>
<symbol id="brand" viewBox="0 0 36 36"><path fill="#0F2B46" d="M18 1 35 10 18 19 1 10Z"/><path fill="#059669" d="m1 14 17 9 17-9v5l-17 9-17-9Zm0 9 17 9 17-9v4l-17 9-17-9Z"/></symbol>
<symbol id="i-check" viewBox="0 0 24 24"><path d="m5 12 4 4L19 6"/></symbol>
<symbol id="i-x" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></symbol>
<symbol id="i-alert" viewBox="0 0 24 24"><path d="M10.3 4a2 2 0 0 1 3.4 0l8.1 14A2 2 0 0 1 20 21H4a2 2 0 0 1-1.8-3ZM12 9v4m0 3.5v.2"/></symbol>
<symbol id="i-back" viewBox="0 0 24 24"><path d="M20 12H4m7-7-7 7 7 7"/></symbol>
<symbol id="i-flask" viewBox="0 0 24 24"><path d="M9 3h6M10 3v6L4 19a2 2 0 0 0 2 3h12a2 2 0 0 0 2-3l-6-10V3M7 15h10"/></symbol>
</defs></svg>
<header class="top">
  <div class="wrap top-row">
    <a class="logo" href="./index.html"><svg aria-hidden="true"><use href="#brand"/></svg>TokenLeak<span>PATROLL</span></a>
    <a class="back" href="./index.html"><svg class="ic" aria-hidden="true"><use href="#i-back"/></svg><span class="bt" data-i="back">TokenLeak 스캐너로 돌아가기</span></a>
    <div class="langs" role="group" aria-label="한국어 / English">
      <button type="button" data-lang="ko" aria-pressed="true">KR</button>
      <button type="button" data-lang="en" aria-pressed="false">EN</button>
    </div>
  </div>
</header>
<main class="wrap">
  <section class="hero">
    <div>
      <p class="eyebrow" data-i="eyebrow">TokenLeak Lab · CTO 파레토 리포트</p>
      <h1 data-i="h1">품질 게이트를 통과한 비용 절감안만 추천합니다</h1>
      <p class="sub" data-i="sub"></p>
      <div class="badges">
        <span class="badge demo"><svg class="ic" aria-hidden="true"><use href="#i-flask"/></svg><span data-i="demo"></span></span>
        <span class="badge mode"><span class="mono" id="mode-badge"></span></span>
      </div>
    </div>
    <p class="meta"><span data-i="generated">생성일</span> <span class="num">__GENERATED__</span></p>
  </section>

  <section aria-labelledby="kpi-h">
    <h2 class="sr" id="kpi-h" data-i="kpi_h">핵심 지표</h2>
    <div class="kpis" id="kpis"></div>
    <div class="winners" id="winners"></div>
  </section>

  <section class="sec" aria-labelledby="pareto-h">
    <div class="grid2">
      <div class="card">
        <div class="sec-head"><h2 id="pareto-h" data-i="pareto_h">비용 vs 품질 파레토</h2><span class="hint" data-i="pareto_hint"></span></div>
        <div class="legend" id="legend"></div>
        <div class="chart" id="chart"><div class="tip" id="tip" role="status" aria-live="polite"></div></div>
      </div>
      <aside class="card" id="breakdown" aria-live="polite"></aside>
    </div>
  </section>

  <section class="sec card" aria-labelledby="mx-h">
    <div class="sec-head"><h2 id="mx-h" data-i="mx_h">4-Gate 평가 매트릭스</h2><span class="hint" data-i="mx_hint"></span></div>
    <table class="mx" id="matrix"></table>
  </section>

  <section class="sec card" aria-labelledby="ttl-h">
    <div class="sec-head"><h2 id="ttl-h" data-i="ttl_h">트래픽 간격 기반 캐시 TTL 순ROI</h2><span class="hint" data-i="ttl_hint"></span></div>
    <div class="ttl" id="ttl"></div>
  </section>

  <section class="sec card" aria-labelledby="diff-h">
    <div class="sec-head"><h2 id="diff-h" data-i="diff_h">트레이스 Diff 인스펙터</h2><span class="hint" id="diff-hint"></span></div>
    <div class="filters" id="filters" role="group"></div>
    <div class="insp">
      <ul class="tlist card" id="tlist" style="padding:6px"></ul>
      <div class="card" id="detail" aria-live="polite"></div>
    </div>
  </section>

  <section class="sec card" aria-labelledby="m-h">
    <div class="sec-head"><h2 id="m-h" data-i="m_h">방법론 &amp; 정직성 고지</h2></div>
    <div class="method" id="method"></div>
  </section>
</main>
__FOOTER__
<script type="application/json" id="report-data">__DATA__</script>
<script>
(function(){
"use strict";
var D=JSON.parse(document.getElementById("report-data").textContent);
var R={};D.recipes.forEach(function(r){R[r.id]=r;});
var BASE=R.baseline, WIN=R[D.recommended]||BASE;
var COLORS={input:"#0F2B46",cache_write:"#D97706",cache_read:"#059669",output:"#64748B",router:"#0EA5E9",retry:"#BE185D"};
var T={
ko:{back:"TokenLeak 스캐너로 돌아가기",eyebrow:"TokenLeak Lab · CTO 파레토 리포트",h1:"품질 게이트를 통과한 비용 절감안만 추천합니다",
sub:"비식별 처리된 실트래픽 형태의 트레이스를 8개 레시피로 재생하고, 스키마·이중 심사 품질·지연·실질 CPK 4개 하드 게이트를 모두 통과한 안만 그린존에 올립니다.",
demo:"샘플 감사 워크로드 데모 (B2B SaaS 고객지원·RAG 에이전트 · 비식별 트레이스 200건) — 실제 고객 성과가 아닙니다",
mode_sim:"mode: simulated · benchmark",mode_live:"mode: live",generated:"생성일",kpi_h:"핵심 지표",
k_base:"베이스라인 CPK",k_win:"추천안(Balanced) CPK",k_month:"월 절감액",k_year:"연 절감액",k_q:"품질 동등성",k_lat:"p95 지연 변화",
per1k:"1,000건당",vs_base:"베이스라인 대비",at_vol:"월 {n}건 기준",dual:"이중 심사 win+tie",gate_le:"게이트 ≤ +10%",
conservative:"Conservative",balanced:"Balanced",aggressive:"Aggressive",recommended:"추천",
pareto_h:"비용 vs 품질 파레토",pareto_hint:"점을 클릭하면 매트릭스 행과 상세 카드가 갱신됩니다",
lg_base:"베이스라인",lg_pass:"4개 게이트 통과",lg_fail:"게이트 실패",lg_front:"파레토 프런티어",lg_zone:"그린존",
x_axis:"1,000건당 실질 비용 (USD)",y_axis:"품질 동등성 %",zone:"그린존 · 동등성 ≥98% · 절감 ≥15%",off:"< {v}% (축 생략)",
mx_h:"4-Gate 평가 매트릭스",mx_hint:"스키마 ≥99.5% · 품질 ≥98.0% · p95 ≤ +10% · CPK 절감 ≥15.0%",
c_recipe:"레시피",c_cpk:"CPK",c_sav:"절감",c_q:"품질 동등성",c_schema:"스키마",c_p95:"p95 지연",c_gates:"게이트",c_res:"판정",
pass:"PASS",fail:"FAIL",ref:"기준",
g_schema_gate:"스키마",g_quality_gate:"품질",g_latency_gate:"지연",g_cpk_gate:"CPK",
gs_schema_gate:"S",gs_quality_gate:"Q",gs_latency_gate:"L",gs_cpk_gate:"$",
bd_metrics:"지표",bd_gates:"하드 게이트",bd_cost:"1,000건당 비용 구성",bd_routes:"트래픽 경로",
m_cpk:"CPK (1,000건당)",m_sav:"절감률",m_q:"품질 동등성",m_judg:"심사 W/T/L",m_schema:"스키마 유효",m_p95:"p95 지연",m_month:"월 비용",m_msav:"월 절감",m_hit:"캐시 적중률",
b_input:"입력",b_cache_write:"캐시 쓰기",b_cache_read:"캐시 읽기",b_output:"출력",b_router:"라우터 호출",b_retry:"승급 재시도",
r_frontier:"Sonnet",r_budget:"Haiku",r_escalated:"Haiku→Sonnet 승급",r_filtered:"필터/응답캐시",r_swap:"GPT-mini",
ttl_h:"트래픽 간격 기반 캐시 TTL 순ROI",ttl_hint:"모든 요청 타임스탬프를 순서대로 재생 — 캐시 쓰기 할증 손실을 사전 차단",
s_req:"요청 수",s_p50:"간격 p50",s_p5:"간격 ≤5분",s_p60:"간격 ≤60분",
pol_no_cache:"no_cache",pol_ephemeral_5m:"5분 캐시",pol_ephemeral_1h:"1시간 캐시",
neg:"NEGATIVE ROI WARNING — 캐시 쓰기 할증으로 오히려 {d} 증가 → 자동 차단",rec:"추천 정책 — no_cache 대비 {d}",
ttl_note:"정적 프리픽스 {s} 토큰 · 평균 동적 {d} 토큰 · 입력 비용 기준 (Anthropic 5m 쓰기 1.25× · 1h 쓰기 2.0× · 읽기 0.10×, 사용 시 TTL 갱신)",
diff_h:"트레이스 Diff 인스펙터",diff_hint:"Baseline vs {w} vs Naive Mini Swap · 감사 주석 트레이스 {n}건",
f_all:"전체",f_changed:"변경됨",f_small:"소형 모델 라우팅",f_escalated:"프런티어 승급",f_naive_failed:"Naive Swap 실패",
input:"비식별 입력",baseline:"Baseline (Sonnet)",winner:"추천안",naive:"Naive Mini Swap",
judge_w:"추천안 이중 심사",judge_n:"Naive Swap 이중 심사",wintie:"{a}/{b} win+tie",
d_tok:"토큰 차이 (입력+출력)",d_cost:"비용 차이 / 건",d_lat:"지연 차이",identical:"출력 동일",
empty:"이 필터에 해당하는 트레이스가 없습니다.",
m_h:"방법론 & 정직성 고지",
m1t:"이 리포트는 무엇인가",m1:["가상의 B2B SaaS 워크로드 200건 (비식별) 기반 샘플 데모입니다.","mode=simulated: 실제 요금표·캐시 이벤트 재생은 정확, 지연·품질은 보정된 모델로 결정적 재현.","실제 진단은 고객 트레이스로 mode=live (실 API 호출 + 이중 심사) 실행."],
m2t:"4개 하드 게이트",m2:["스키마: JSON·필수 키 유효성 ≥ 99.5%","품질: 2개 심사 모델 × 위치 교환 A/B, win+tie ≥ 98.0%","지연: p95 변화 ≤ +10% (비동기 야간 배치는 제외)","CPK: 캐시 쓰기·라우터·재시도 포함 절감 ≥ 15.0%"],
m3t:"요금 기준",m3:["Sonnet $3 / $15 · Haiku $1 / $5 · GPT-mini $0.25 / $2 (1M 토큰, 공개 정가 기준 · SOW에서 재확인)","Batch API 50% 할인 · 라우터 호출 비용 포함","월 {n}건 가정으로 월·연 절감액 환산"]},
en:{back:"Back to TokenLeak Scanner",eyebrow:"TokenLeak Lab · CTO Pareto Report",h1:"Only cost cuts that pass every quality gate get recommended",
sub:"We replay sanitized, production-shaped traces through 8 recipes and admit a recipe to the Green Zone only if it clears all 4 hard gates: schema, dual-judge quality, latency and true CPK.",
demo:"Sample Audited Workload Demo (B2B SaaS Support & RAG Agent · 200 Sanitized Traces) — not a real customer result",
mode_sim:"mode: simulated · benchmark",mode_live:"mode: live",generated:"Generated",kpi_h:"Key metrics",
k_base:"Baseline CPK",k_win:"Recommended (Balanced) CPK",k_month:"Monthly savings",k_year:"Annual savings",k_q:"Quality parity",k_lat:"p95 latency delta",
per1k:"per 1,000 requests",vs_base:"vs baseline",at_vol:"at {n} req / month",dual:"dual-judge win+tie",gate_le:"gate ≤ +10%",
conservative:"Conservative",balanced:"Balanced",aggressive:"Aggressive",recommended:"Recommended",
pareto_h:"Cost vs Quality Pareto",pareto_hint:"Click a dot to update the matrix row and the breakdown card",
lg_base:"Baseline",lg_pass:"Passes all 4 gates",lg_fail:"Fails a gate",lg_front:"Pareto frontier",lg_zone:"Green Zone",
x_axis:"True cost per 1,000 requests (USD)",y_axis:"Quality parity %",zone:"Green Zone · parity ≥98% · savings ≥15%",off:"< {v}% (axis break)",
mx_h:"4-Gate Evaluation Matrix",mx_hint:"Schema ≥99.5% · Quality ≥98.0% · p95 ≤ +10% · CPK savings ≥15.0%",
c_recipe:"Recipe",c_cpk:"CPK",c_sav:"Savings",c_q:"Quality parity",c_schema:"Schema",c_p95:"p95 latency",c_gates:"Gates",c_res:"Result",
pass:"PASS",fail:"FAIL",ref:"Reference",
g_schema_gate:"Schema",g_quality_gate:"Quality",g_latency_gate:"Latency",g_cpk_gate:"CPK",
gs_schema_gate:"S",gs_quality_gate:"Q",gs_latency_gate:"L",gs_cpk_gate:"$",
bd_metrics:"Metrics",bd_gates:"Hard gates",bd_cost:"Cost mix per 1,000 requests",bd_routes:"Traffic routes",
m_cpk:"CPK (per 1k)",m_sav:"Savings",m_q:"Quality parity",m_judg:"Judge W/T/L",m_schema:"Schema valid",m_p95:"p95 latency",m_month:"Monthly cost",m_msav:"Monthly savings",m_hit:"Cache hit rate",
b_input:"Input",b_cache_write:"Cache write",b_cache_read:"Cache read",b_output:"Output",b_router:"Router calls",b_retry:"Escalation retries",
r_frontier:"Sonnet",r_budget:"Haiku",r_escalated:"Haiku→Sonnet escalated",r_filtered:"Filter / response cache",r_swap:"GPT-mini",
ttl_h:"Traffic-Interval Cache TTL Net-ROI",ttl_hint:"Every request timestamp is replayed in order — cache-write premiums are caught before they hit the bill",
s_req:"Requests",s_p50:"Gap p50",s_p5:"Gaps ≤5m",s_p60:"Gaps ≤60m",
pol_no_cache:"no_cache",pol_ephemeral_5m:"5m cache",pol_ephemeral_1h:"1h cache",
neg:"NEGATIVE ROI WARNING — write premiums raise cost by {d} → blocked automatically",rec:"Recommended policy — {d} vs no_cache",
ttl_note:"Static prefix {s} tokens · mean dynamic {d} tokens · input cost only (Anthropic 5m write 1.25× · 1h write 2.0× · read 0.10×, TTL refreshed on use)",
diff_h:"Side-by-Side Trace Diff Inspector",diff_hint:"Baseline vs {w} vs Naive Mini Swap · {n} audited traces",
f_all:"All",f_changed:"Changed",f_small:"Routed to Small",f_escalated:"Escalated to Frontier",f_naive_failed:"Failed Naive Swap",
input:"Redacted input",baseline:"Baseline (Sonnet)",winner:"Recommended",naive:"Naive Mini Swap",
judge_w:"Recommended · dual judge",judge_n:"Naive swap · dual judge",wintie:"{a}/{b} win+tie",
d_tok:"Token diff (in+out)",d_cost:"Cost diff / request",d_lat:"Latency diff",identical:"identical output",
empty:"No traces match this filter.",
m_h:"Methodology & honesty notice",
m1t:"What this report is",m1:["A sample demo on a synthetic, sanitized 200-trace B2B SaaS workload.","mode=simulated: rate cards and cache event replay are exact; latency and quality use calibrated, deterministic models.","Paid audits run mode=live on the client's own traces (real API calls + dual judges)."],
m2t:"The 4 hard gates",m2:["Schema: JSON / required-key validity ≥ 99.5%","Quality: 2 judge models × position-swapped A/B, win+tie ≥ 98.0%","Latency: p95 delta ≤ +10% (async nightly batch excluded)","CPK: savings ≥ 15.0% incl. cache writes, router calls and retries"],
m3t:"Pricing basis",m3:["Sonnet $3 / $15 · Haiku $1 / $5 · GPT-mini $0.25 / $2 per 1M tokens (public list prices · re-confirmed in the SOW)","Batch API 50% discount · router call cost included","Monthly / annual savings assume {n} requests per month"]}
};
var lang=(function(){try{var q=new URLSearchParams(location.search).get("lang");if(q==="en"||q==="ko")return q;var s=localStorage.getItem("tlp-lang");if(s==="en"||s==="ko")return s;}catch(e){}return "ko";})();
var selRecipe=WIN.id, filter="all", selTrace=null;
function t(k,v){var s=(T[lang][k]!==undefined?T[lang][k]:T.ko[k]);if(s===undefined)return k;if(v&&typeof s==="string"){for(var p in v)s=s.split("{"+p+"}").join(v[p]);}return s;}
function L(o){return o?(o[lang]||o.ko||o.en||""):"";}
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];});}
function nf(v,d){return Number(v).toLocaleString("en-US",{minimumFractionDigits:d,maximumFractionDigits:d});}
function usd(v,d){d=d==null?2:d;return(v<0?"−$":"$")+nf(Math.abs(v),d);}
function pct(v,d){return nf(v,d==null?1:d)+"%";}
function sgn(v,d){return(v>0?"+":v<0?"−":"±")+nf(Math.abs(v),d==null?1:d)+"%";}
function ic(id,c){return'<svg class="ic'+(c?" "+c:"")+'" aria-hidden="true"><use href="#'+id+'"/></svg>';}
function $(id){return document.getElementById(id);}

function statusPill(r){
  if(r.status==="reference")return'<span class="pill ref">'+t("ref")+'</span>';
  if(r.status==="pass")return'<span class="pill pass">'+ic("i-check")+t("pass")+'</span>';
  return'<span class="pill fail">'+ic("i-x")+t("fail")+" · "+r.failed.map(function(g){return t("g_"+g);}).join(", ")+'</span>';
}

function renderStatic(){
  document.documentElement.lang=lang;
  document.title=lang==="ko"?"TokenLeak PATROLL — CTO 파레토 리포트":"TokenLeak PATROLL — CTO Pareto Report";
  document.querySelectorAll("[data-i]").forEach(function(el){el.textContent=t(el.getAttribute("data-i"));});
  document.querySelectorAll(".langs button").forEach(function(b){b.setAttribute("aria-pressed",String(b.getAttribute("data-lang")===lang));});
  $("mode-badge").textContent=D.meta.mode==="simulated"?t("mode_sim"):t("mode_live");
}

function renderKpis(){
  var m=WIN.m, b=BASE.m, n=nf(D.meta.monthly_requests,0);
  var k=[
    {k:t("k_base"),v:usd(b.cpk),d:t("per1k")},
    {k:t("k_win"),v:usd(m.cpk),d:'<span class="good">'+sgn(-m.sav)+"</span> "+t("vs_base"),hl:1},
    {k:t("k_month"),v:usd(m.monthly_sav,0),d:t("at_vol",{n:n}),hl:1},
    {k:t("k_year"),v:usd(m.monthly_sav*12,0),d:t("at_vol",{n:n})},
    {k:t("k_q"),v:pct(m.parity),d:t("dual")},
    {k:t("k_lat"),v:sgn(m.p95d),d:t("gate_le"),good:m.p95d<=10}
  ];
  $("kpis").innerHTML=k.map(function(x){return'<div class="card kpi'+(x.hl?" hl":"")+'"><div class="k">'+x.k+'</div><div class="v'+(x.good?" good":"")+'">'+x.v+'</div><div class="d">'+x.d+'</div></div>';}).join("");
  $("winners").innerHTML=["conservative","balanced","aggressive"].map(function(role){
    var r=R[D.winners[role]];if(!r)return"";
    return'<button type="button" class="win'+(selRecipe===r.id?" on":"")+'" data-recipe="'+r.id+'"><span class="role">'+t(role)+(r.id===D.recommended?'<span class="rec">'+t("recommended")+'</span>':"")+'</span><span class="nm">'+esc(L(r.name))+'</span><span class="nums"><span class="good">'+sgn(-r.m.sav)+'</span><span>'+pct(r.m.parity)+' parity</span><span>'+usd(r.m.cpk)+' / 1k</span></span></button>';
  }).join("");
}

function niceStep(range){var raw=range/6,p=Math.pow(10,Math.floor(Math.log10(raw))),f=raw/p;return(f<1.5?1:f<3.5?2:f<7.5?5:10)*p;}

function renderChart(){
  var box=$("chart"), tip=$("tip");
  var W=Math.max(300,Math.round(box.clientWidth||700)), narrow=W<560;
  var H=narrow?340:470, ml=narrow?44:54, mr=narrow?14:22, mt=16, band=40, mb=narrow?72:76;
  var pw=W-ml-mr, ph=H-mt-mb-band;
  var on=D.recipes.filter(function(r){return r.m.parity>=95;});
  var lo=Math.min(97,Math.floor(Math.min.apply(null,on.map(function(r){return r.m.parity;}))-0.5));
  var hi=100.25, xmax=Math.max.apply(null,D.recipes.map(function(r){return r.m.cpk;}))*1.08;
  function X(v){return ml+v/xmax*pw;}
  function Y(v){return mt+(hi-v)/(hi-lo)*ph;}
  var s=[];
  s.push('<svg viewBox="0 0 '+W+' '+H+'" width="'+W+'" height="'+H+'" role="img" aria-label="'+esc(t("pareto_h"))+'">');
  var zx=X(BASE.m.cpk*(1-D.meta.gates.cpk_gate.threshold/100)), zy=Y(D.meta.gates.quality_gate.threshold);
  s.push('<rect x="'+X(0)+'" y="'+Y(hi)+'" width="'+(zx-X(0))+'" height="'+(zy-Y(hi))+'" fill="#ECFDF5" stroke="#059669" stroke-dasharray="4 4" stroke-width="1" rx="4"/>');
  var xs=niceStep(xmax);
  for(var gx=0;gx<=xmax+1e-9;gx+=xs){s.push('<line x1="'+X(gx)+'" x2="'+X(gx)+'" y1="'+mt+'" y2="'+(mt+ph)+'" stroke="#EEF2F6"/><text x="'+X(gx)+'" y="'+(mt+ph+band+18)+'" text-anchor="middle" class="num">$'+nf(gx,0)+'</text>');}
  var ys=(hi-lo)>4?1:0.5;
  for(var gy=Math.ceil(lo/ys)*ys;gy<=100+1e-9;gy+=ys){s.push('<line x1="'+ml+'" x2="'+(ml+pw)+'" y1="'+Y(gy)+'" y2="'+Y(gy)+'" stroke="#EEF2F6"/><text x="'+(ml-8)+'" y="'+(Y(gy)+4)+'" text-anchor="end" class="num">'+nf(gy,ys<1?1:0)+'</text>');}
  s.push('<line x1="'+ml+'" x2="'+(ml+pw)+'" y1="'+(mt+ph)+'" y2="'+(mt+ph)+'" stroke="#CBD5E1"/>');
  var by=mt+ph+band/2;
  s.push('<rect x="'+ml+'" y="'+(mt+ph+6)+'" width="'+pw+'" height="'+(band-10)+'" fill="#FFFBEB" rx="4"/>');
  s.push('<text x="'+(ml+pw-8)+'" y="'+(by+4)+'" text-anchor="end" class="num" style="fill:#B45309">'+esc(t("off",{v:nf(lo,0)}))+'</text>');
  s.push('<path d="M'+(ml-6)+' '+(mt+ph+2)+'l12 -5M'+(ml-6)+' '+(mt+ph+7)+'l12 -5" stroke="#94A3B8"/>');
  s.push('<text x="'+(zx-8)+'" y="'+(zy-8)+'" text-anchor="end" class="zone-t">'+esc(t("zone"))+'</text>');
  s.push('<text x="'+(ml+pw/2)+'" y="'+(H-14)+'" text-anchor="middle" class="axis-t">'+esc(t("x_axis"))+'</text>');
  s.push('<text transform="translate(12 '+(mt+ph/2)+') rotate(-90)" text-anchor="middle" class="axis-t">'+esc(t("y_axis"))+'</text>');
  var fr=D.frontier.map(function(id){return R[id];}).filter(Boolean).sort(function(a,b){return a.m.cpk-b.m.cpk;});
  if(fr.length>1)s.push('<polyline fill="none" stroke="#059669" stroke-width="2" stroke-dasharray="5 4" opacity=".65" points="'+fr.map(function(r){return X(r.m.cpk)+","+Y(r.m.parity2);}).join(" ")+'"/>');
  var order=D.recipes.slice().sort(function(a,b){return a.m.cpk-b.m.cpk;});
  order.forEach(function(r,i){
    var off=r.m.parity<lo, cx=X(r.m.cpk), cy=off?by:Y(r.m.parity2), sel=r.id===selRecipe;
    var fill=r.status==="reference"?"#0F2B46":r.status==="pass"?"#059669":"#D97706";
    var shape=r.status==="reference"?'<rect x="'+(cx-6.5)+'" y="'+(cy-6.5)+'" width="13" height="13" rx="2.5" fill="'+fill+'" stroke="#fff" stroke-width="2"/>':
      r.status==="fail"?'<path d="M'+cx+' '+(cy-8)+'L'+(cx+8)+' '+(cy+6)+'L'+(cx-8)+' '+(cy+6)+'Z" fill="'+fill+'" stroke="#fff" stroke-width="2" stroke-linejoin="round"/>':
      '<circle cx="'+cx+'" cy="'+cy+'" r="7" fill="'+fill+'" stroke="#fff" stroke-width="2"/>';
    var show=!narrow||r.role||r.status!=="pass";
    var above=(i%2===0);
    var ly=off?cy+4:(above?cy-13:cy+21), anchor="middle", lx=cx;
    if(off){anchor="start";lx=cx+13;}
    else if(cx>ml+pw-40){anchor="end";lx=cx+4;}
    else if(cx<ml+40){anchor="start";lx=cx-4;}
    var label=(r.role?t(r.role)+" · ":"")+r.short+(off?" · "+pct(r.m.parity):"");
    s.push('<g class="dot" tabindex="0" role="button" data-recipe="'+r.id+'" aria-label="'+esc(L(r.name)+" — "+usd(r.m.cpk)+", "+pct(r.m.parity))+'" aria-pressed="'+sel+'">'+
      '<circle class="ring" cx="'+cx+'" cy="'+cy+'" r="12.5" fill="none" stroke="'+(sel?"#0F2B46":"transparent")+'" stroke-width="2"/>'+shape+
      '<circle cx="'+cx+'" cy="'+cy+'" r="17" fill="transparent"/>'+
      (show?'<text x="'+lx+'" y="'+ly+'" text-anchor="'+anchor+'" class="lbl'+(r.role||r.status!=="pass"?"":" dim")+'">'+esc(label)+'</text>':"")+'</g>');
  });
  s.push("</svg>");
  box.innerHTML=s.join("");box.appendChild(tip);
  box.querySelectorAll(".dot").forEach(function(g){
    var r=R[g.getAttribute("data-recipe")];
    function show(){
      tip.innerHTML="<b>"+esc(L(r.name))+"</b>"+[[t("c_cpk"),usd(r.m.cpk)],[t("c_sav"),sgn(-r.m.sav)],[t("c_q"),pct(r.m.parity2,2)],[t("c_schema"),r.m.schema==null?"—":pct(r.m.schema2,2)],[t("c_p95"),sgn(r.m.p95d)]].map(function(p){return'<div class="r"><span>'+p[0]+"</span><span>"+p[1]+"</span></div>";}).join("")+'<div style="margin-top:4px">'+(r.status==="fail"?"✕ "+r.failed.map(function(x){return t("g_"+x);}).join(", "):r.status==="pass"?"✓ "+t("lg_pass"):t("ref"))+"</div>";
      var c=g.querySelector("circle"), bx=box.getBoundingClientRect(), gb=c.getBoundingClientRect();
      tip.classList.add("on");
      var tw=tip.offsetWidth, th=tip.offsetHeight, x=gb.left-bx.left+gb.width/2-tw/2, y=gb.top-bx.top-th-10;
      x=Math.max(0,Math.min(x,bx.width-tw)); if(y<0)y=gb.bottom-bx.top+10;
      tip.style.left=x+"px";tip.style.top=y+"px";
    }
    function hide(){tip.classList.remove("on");}
    g.addEventListener("mouseenter",show);g.addEventListener("mouseleave",hide);
    g.addEventListener("focus",show);g.addEventListener("blur",hide);
    g.addEventListener("click",function(){selectRecipe(r.id);});
    g.addEventListener("keydown",function(e){if(e.key==="Enter"||e.key===" "){e.preventDefault();selectRecipe(r.id);}});
  });
}

function renderLegend(){
  $("legend").innerHTML=[["lg-base","lg_base"],["lg-pass","lg_pass"],["lg-fail","lg_fail"],["lg-front","lg_front"],["lg-zone","lg_zone"]].map(function(x){return'<span><i class="'+x[0]+'"></i>'+t(x[1])+"</span>";}).join("");
}

function renderBreakdown(){
  var r=R[selRecipe], m=r.m;
  var h='<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center"><span class="tierchip">'+esc(L(D.tiers[String(r.tier)]))+"</span>"+statusPill(r)+(r.role?'<span class="pill role">'+t(r.role)+"</span>":"")+"</div>";
  h+='<div class="bd-name">'+esc(L(r.name))+'</div><p class="bd-desc">'+esc(L(r.desc))+"</p>";
  h+='<p class="cap">'+t("bd_metrics")+'</p><dl class="dl">'+[[t("m_cpk"),usd(m.cpk)],[t("m_sav"),r.id==="baseline"?"—":sgn(-m.sav)],[t("m_q"),r.id==="baseline"?"—":pct(m.parity2,2)],[t("m_judg"),r.id==="baseline"?"—":m.judg.win+" / "+m.judg.tie+" / "+m.judg.loss],[t("m_schema"),m.schema==null?"—":pct(m.schema2,2)],[t("m_p95"),nf(m.p95,0)+" ms"+(r.id==="baseline"?"":" ("+sgn(m.p95d)+")")],[t("m_month"),usd(m.monthly,0)],[t("m_msav"),r.id==="baseline"?"—":usd(m.monthly_sav,0)]].map(function(p){return"<div><dt>"+p[0]+"</dt><dd>"+p[1]+"</dd></div>";}).join("")+"</dl>";
  if(r.id!=="baseline"){
    h+='<p class="cap">'+t("bd_gates")+'</p><ul class="gl">'+Object.keys(r.gates).map(function(k){var g=r.gates[k];var v=g.v==null?"—":(k==="latency_gate"?sgn(g.v):pct(g.v,k==="cpk_gate"?1:2));return'<li class="'+(g.ok?"":"x")+'"><span style="display:flex;align-items:center;gap:6px;font-weight:600" class="'+(g.ok?"good":"bad")+'">'+ic(g.ok?"i-check":"i-x")+t("g_"+k)+'</span><span class="gv">'+v+" "+(g.op==="<="?"≤":"≥")+" "+(k==="latency_gate"?"+"+g.t+"%":g.t+"%")+"</span></li>";}).join("")+"</ul>";
  }
  var keys=Object.keys(m.bd), tot=keys.reduce(function(a,k){return a+m.bd[k];},0)||1;
  h+='<p class="cap">'+t("bd_cost")+" · "+usd(m.cpk)+'</p><div class="stack" role="img" aria-label="'+esc(t("bd_cost"))+'">'+keys.filter(function(k){return m.bd[k]>0;}).map(function(k){return'<span style="flex:'+m.bd[k]/tot+";background:"+COLORS[k]+'" title="'+esc(t("b_"+k))+'"></span>';}).join("")+"</div>";
  h+='<ul class="stack-l">'+keys.map(function(k){return'<li><i style="background:'+COLORS[k]+'"></i>'+t("b_"+k)+"<b>"+usd(m.bd[k])+"</b></li>";}).join("")+"</ul>";
  h+='<p class="cap">'+t("bd_routes")+'</p><div class="routes">'+Object.keys(m.routes).map(function(k){return"<span>"+t("r_"+k)+" · "+pct(m.routes[k]/D.meta.traces*100,0)+"</span>";}).join("")+(m.hit>0?"<span>"+t("m_hit")+" · "+pct(m.hit,0)+"</span>":"")+"</div>";
  $("breakdown").innerHTML=h;
}

function renderMatrix(){
  var head="<thead><tr>"+["c_recipe","c_cpk","c_sav","c_q","c_schema","c_p95","c_gates","c_res"].map(function(k){return"<th scope=col>"+t(k)+"</th>";}).join("")+"</tr></thead>";
  var rows=D.recipes.map(function(r){
    var m=r.m, isB=r.id==="baseline";
    var gates=isB?'<span class="hint">—</span>':'<span class="gates">'+Object.keys(r.gates).map(function(k){var g=r.gates[k];return'<span class="g '+(g.ok?"ok":"no")+'" title="'+esc(t("g_"+k))+'">'+t("gs_"+k)+ic(g.ok?"i-check":"i-x")+"</span>";}).join("")+"</span>";
    function cls(k){return!isB&&!r.gates[k].ok?" bad":"";}
    return'<tr data-recipe="'+r.id+'" tabindex="0" class="'+(r.id===selRecipe?"sel ":"")+(r.status==="fail"?"failrow":"")+'" aria-selected="'+(r.id===selRecipe)+'">'+
      '<td data-l="'+t("c_recipe")+'"><span class="rn">'+esc(L(r.name))+'</span><span class="rt">'+esc(L(D.tiers[String(r.tier)]))+"</span></td>"+
      '<td class="n" data-l="'+t("c_cpk")+'">'+usd(m.cpk)+"</td>"+
      '<td class="n'+cls("cpk_gate")+(isB?"":" good")+'" data-l="'+t("c_sav")+'">'+(isB?"—":sgn(-m.sav))+"</td>"+
      '<td class="n'+cls("quality_gate")+'" data-l="'+t("c_q")+'">'+(isB?"—":pct(m.parity2,2))+"</td>"+
      '<td class="n'+cls("schema_gate")+'" data-l="'+t("c_schema")+'">'+(m.schema==null?"—":pct(m.schema2,2))+"</td>"+
      '<td class="n'+cls("latency_gate")+'" data-l="'+t("c_p95")+'"><span>'+nf(m.p95,0)+" ms"+(isB?"":' <span class="hint">('+sgn(m.p95d)+")</span>")+"</span></td>"+
      '<td data-l="'+t("c_gates")+'">'+gates+"</td>"+
      '<td data-l="'+t("c_res")+'"><span class="res">'+statusPill(r)+(r.role?'<span class="pill role">'+t(r.role)+"</span>":"")+"</span></td></tr>";
  }).join("");
  var tb=$("matrix");tb.innerHTML=head+"<tbody>"+rows+"</tbody>";
  tb.querySelectorAll("tbody tr").forEach(function(tr){
    tr.addEventListener("click",function(){selectRecipe(tr.getAttribute("data-recipe"));});
    tr.addEventListener("keydown",function(e){if(e.key==="Enter"||e.key===" "){e.preventDefault();selectRecipe(tr.getAttribute("data-recipe"));}});
  });
}

function fmtGap(s){if(s==null)return"—";return s<90?nf(s,0)+"s":nf(s/60,1)+"m";}
function renderTTL(){
  $("ttl").innerHTML=D.ttl.map(function(e){
    var max=Math.max.apply(null,e.policies.map(function(p){return p.cpk;}));
    var h='<div class="ep"><h3>'+esc(L(e.label))+'</h3><span class="epid">'+esc(e.ep)+"</span>";
    h+='<dl class="stats">'+[[t("s_req"),nf(e.requests,0)],[t("s_p50"),fmtGap(e.p50)],[t("s_p5"),pct(e.pct5,0)],[t("s_p60"),pct(e.pct60,0)]].map(function(p){return"<div><dt>"+p[0]+"</dt><dd>"+p[1]+"</dd></div>";}).join("")+"</dl>";
    h+=e.policies.map(function(p){
      var rec=p.id===e.recommended&&p.id!=="no_cache";
      var c=p.neg?"neg":rec?"rec":"";
      var flag=p.neg?'<div class="flag">'+ic("i-alert")+"<span>"+esc(t("neg",{d:sgn(p.delta)}))+"</span></div>":rec?'<div class="flag">'+ic("i-check")+"<span>"+esc(t("rec",{d:sgn(p.delta)}))+"</span></div>":"";
      return'<div class="pol '+c+'"><span class="pn">'+t("pol_"+p.id)+'</span><div class="bar"><span style="width:'+(p.cpk/max*100).toFixed(1)+'%"></span></div><span class="pv">'+usd(p.cpk)+" · "+(p.id==="no_cache"?"—":'<b class="'+(p.delta>0?"bad":"good")+'">'+sgn(p.delta)+"</b>")+"</span>"+flag+"</div>";
    }).join("");
    h+='<p class="hint" style="margin-top:10px">'+esc(t("ttl_note",{s:nf(e.static,0),d:nf(e.dyn,0)}))+"</p></div>";
    return h;
  }).join("");
}

var FILTERS=["all","changed","small","escalated","naive_failed"];
function visibleTraces(){return D.traces.filter(function(x){return filter==="all"||x.tags.indexOf(filter)>=0;});}
function routeLabel(s){return s.route==="filtered"?(s.served_by==="template"?(lang==="ko"?"템플릿 ($0)":"Template ($0)"):(lang==="ko"?"응답 캐시":"Response cache")):t("r_"+s.route);}
function hl(s){return esc(s).replace(/\[(?:[A-Z]+_)+\d+\]/g,function(m){return'<mark class="ph">'+m+"</mark>";});}
function vcount(v){var ok=v.filter(function(x){return x!=="loss";}).length;return{ok:ok,n:v.length};}
function renderDiff(){
  $("diff-hint").textContent=t("diff_hint",{w:WIN.short,n:D.traces.length});
  $("filters").setAttribute("aria-label",t("diff_h"));
  $("filters").innerHTML=FILTERS.map(function(f){var n=f==="all"?D.traces.length:D.traces.filter(function(x){return x.tags.indexOf(f)>=0;}).length;return'<button type="button" class="chip" data-f="'+f+'" aria-pressed="'+(filter===f)+'">'+t("f_"+f)+"<b>"+n+"</b></button>";}).join("");
  $("filters").querySelectorAll(".chip").forEach(function(b){b.addEventListener("click",function(){filter=b.getAttribute("data-f");var v=visibleTraces();if(!v.some(function(x){return x.id===selTrace;}))selTrace=v.length?v[0].id:null;renderDiff();});});
  var vis=visibleTraces();
  if(selTrace===null&&vis.length)selTrace=vis[0].id;
  $("tlist").innerHTML=vis.length?vis.map(function(x){return'<li><button type="button" data-t="'+x.id+'" aria-current="'+(x.id===selTrace)+'"><span class="tt">'+esc(L(x.title))+'</span><span class="tm"><span class="mono">'+x.id+"</span><span>"+esc(x.endpoint)+"</span><span>"+(x.lang||"").toUpperCase()+"</span><span>"+esc(routeLabel(x.winner))+"</span></span></button></li>";}).join(""):'<li class="empty">'+t("empty")+"</li>";
  $("tlist").querySelectorAll("button[data-t]").forEach(function(b){b.addEventListener("click",function(){selTrace=b.getAttribute("data-t");renderDiff();if(window.innerWidth<900)$("detail").scrollIntoView({behavior:"smooth",block:"start"});});});
  var x=D.traces.filter(function(y){return y.id===selTrace;})[0];
  if(!x||!vis.length){$("detail").innerHTML='<p class="empty">'+t("empty")+"</p>";return;}
  var tagHtml=x.tags.map(function(g){return'<span class="tag '+(g==="naive_failed"?"a":"g")+'">'+t("f_"+g)+"</span>";}).join("");
  var h='<div class="dh"><h3>'+esc(L(x.title))+'</h3><span class="tag">'+x.id+'</span><span class="tag">'+esc(x.endpoint)+'</span><span class="tag">'+(x.lang||"").toUpperCase()+'</span><span class="tag">c='+nf(x.complexity,2)+"</span>"+tagHtml+"</div>";
  h+='<div class="inbox"><p class="cap">'+t("input")+"</p>"+hl(x.input)+"</div>";
  function col(cls,title,side,extra){
    return'<div class="col '+cls+'"><div class="col-h"><span>'+title+"</span><span class=\"tag\">"+esc(routeLabel(side))+"</span></div><pre>"+hl(side.output)+'</pre><div class="col-f"><span>'+nf(side.in,0)+" in</span><span>"+nf(side.out,0)+" out</span><span>"+usd(side.cost,4)+"</span><span>"+nf(side.latency,0)+" ms</span>"+(extra||"")+"</div></div>";
  }
  var same=x.tags.indexOf("changed")<0;
  h+='<div class="cols">'+col("",t("baseline"),x.baseline)+col("w",t("winner")+" · "+esc(WIN.short),x.winner,same?'<span class="good">'+t("identical")+"</span>":"")+(x.naive?col("nv",t("naive"),x.naive):"")+"</div>";
  var wv=vcount(x.winner.verdicts), nvv=x.naive?vcount(x.naive.verdicts):null;
  h+='<div class="judge"><div class="jb"><span class="js '+(wv.ok/wv.n>=0.98?"good":"bad")+'">'+ic(wv.ok===wv.n?"i-check":"i-alert")+" "+t("judge_w")+" · "+t("wintie",{a:wv.ok,b:wv.n})+"</span><p>"+esc(L(x.rationale))+"</p></div>";
  if(nvv)h+='<div class="jb" style="background:'+(nvv.ok<nvv.n/2?"#FFFBEB":"#F8FAFC")+'"><span class="js '+(nvv.ok<nvv.n/2?"bad":"good")+'">'+t("judge_n")+" · "+t("wintie",{a:nvv.ok,b:nvv.n})+"</span><p>"+esc(L(x.naive_rationale))+"</p></div>";
  h+="</div>";
  var dt=(x.winner.in+x.winner.out)-(x.baseline.in+x.baseline.out), dc=x.winner.cost-x.baseline.cost, dl=x.winner.latency-x.baseline.latency;
  var dcp=x.baseline.cost?dc/x.baseline.cost*100:0;
  h+='<dl class="delta"><div><dt>'+t("d_tok")+"</dt><dd>"+(dt>0?"+":dt<0?"−":"±")+nf(Math.abs(dt),0)+"</dd></div><div><dt>"+t("d_cost")+'</dt><dd class="'+(dc<=0?"good":"bad")+'">'+(dc<0?"−":"+")+"$"+nf(Math.abs(dc),4)+" ("+sgn(dcp)+")</dd></div><div><dt>"+t("d_lat")+"</dt><dd>"+(dl>0?"+":dl<0?"−":"±")+nf(Math.abs(dl),0)+" ms</dd></div></dl>";
  $("detail").innerHTML=h;
}

function renderMethod(){
  var n=nf(D.meta.monthly_requests,0);
  $("method").innerHTML=[["m1t","m1"],["m2t","m2"],["m3t","m3"]].map(function(p){return"<div><h3>"+t(p[0])+"</h3><ul>"+t(p[1]).map(function(li){return"<li>"+esc(li.split("{n}").join(n))+"</li>";}).join("")+"</ul></div>";}).join("");
}

function selectRecipe(id){selRecipe=id;renderKpis();bindWinners();renderChart();renderBreakdown();renderMatrix();}
function bindWinners(){$("winners").querySelectorAll(".win").forEach(function(b){b.addEventListener("click",function(){selectRecipe(b.getAttribute("data-recipe"));});});}
function renderAll(){renderStatic();renderKpis();bindWinners();renderLegend();renderChart();renderBreakdown();renderMatrix();renderTTL();renderDiff();renderMethod();}

document.querySelectorAll(".langs button").forEach(function(b){b.addEventListener("click",function(){lang=b.getAttribute("data-lang");try{localStorage.setItem("tlp-lang",lang);}catch(e){}renderAll();});});
var rz,lastW=0;window.addEventListener("resize",function(){clearTimeout(rz);rz=setTimeout(function(){var w=$("chart").clientWidth;if(w!==lastW){lastW=w;renderChart();}},120);});
renderAll();lastW=$("chart").clientWidth;
})();
</script>
</body>
</html>
"""


def main(argv=None):
    p = argparse.ArgumentParser(prog="tokenleak_lab.report_generator", description="Generate the CTO Pareto HTML report.")
    p.add_argument("--traces", default=DEFAULT_TRACES)
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--mode", choices=["simulate", "live"], default="simulate")
    p.add_argument("--monthly-requests", type=int, default=400000)
    p.add_argument("--redact-terms", default="", help="comma-separated custom terms to redact before analysis")
    p.add_argument("--limit", type=int, default=None)
    args = p.parse_args(argv)
    terms = [x for x in args.redact_terms.split(",") if x.strip()]
    out, result, payload = generate(args.traces, args.out, args.mode, args.monthly_requests, terms, args.limit)
    print(pareto_engine.summarize(result))
    print("report -> %s (%d bytes, %d showcase traces)" % (out, os.path.getsize(out), len(payload["traces"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
