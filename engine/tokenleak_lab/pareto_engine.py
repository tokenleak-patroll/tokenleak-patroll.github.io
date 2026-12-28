"""Recipe Matrix Replay Runner + 4-Gate Eval Harness + Pareto Green-Zone winners.

Two execution modes share one aggregation / gating / Pareto pipeline:

``--mode simulate`` (default, offline, deterministic)
    Replays the sanitized traces through every recipe using the trace features
    (token counts, timestamps, complexity, output contract), the exact provider
    rate card, exact per-(endpoint, model) cache event replay from
    :mod:`ttl_simulator`, and *calibrated* latency / quality / schema models.
    Every random draw is a SHA-256 hash of (trace, recipe, purpose), so the same
    input always yields byte-identical output. Results are labeled
    ``"simulated"`` — use them for demos, tests and pre-sales sizing only.

``--mode live``
    Executes recipes against the real OpenAI / Anthropic HTTP APIs (stdlib
    ``urllib``), validates JSON outputs against a strict schema, and scores
    quality with two distinct judge models in position-swapped A/B pairs.

The 4 hard gates (ALL must pass for a recipe to enter the Green Zone):

    schema_gate   JSON / required-key validity           >= 99.5 %
    quality_gate  dual-judge pairwise win+tie parity      >= 98.0 %
    latency_gate  p95 latency delta vs baseline           <= +10 %
    cpk_gate      true cost / 1k requests savings         >= 15.0 %
                  (incl. cache-write overhead, router calls, fallback retries)
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections import OrderedDict

try:  # package import
    from . import ttl_simulator
    from .sanitizer import parse_timestamp, percentile, read_jsonl
except ImportError:  # executed as a plain script
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from tokenleak_lab import ttl_simulator  # noqa: E402
    from tokenleak_lab.sanitizer import parse_timestamp, percentile, read_jsonl  # noqa: E402

# --------------------------------------------------------------------------- #
# Reference rate card (USD / 1M tokens, public list prices). Override per SOW.
# --------------------------------------------------------------------------- #

MODELS = OrderedDict([
    ("claude-sonnet-4-5", {"provider": "anthropic", "tier": "frontier", "input": 3.00, "output": 15.00,
                           "latency": 1.00, "min_cache": 1024, "schema_fail": 0.004}),
    ("claude-haiku-4-5", {"provider": "anthropic", "tier": "budget", "input": 1.00, "output": 5.00,
                          "latency": 0.58, "min_cache": 2048, "schema_fail": 0.010}),
    ("gpt-5-mini", {"provider": "openai", "tier": "budget", "input": 0.25, "output": 2.00,
                    "latency": 0.52, "min_cache": 1024, "schema_fail": 0.0015}),
    ("gpt-5", {"provider": "openai", "tier": "frontier", "input": 1.25, "output": 10.00,
               "latency": 1.10, "min_cache": 1024, "schema_fail": 0.004}),
])

BASELINE_MODEL = "claude-sonnet-4-5"
BUDGET_MODEL = "claude-haiku-4-5"
ROUTER_MODEL = "claude-haiku-4-5"
ROUTER_TOKENS = (260, 3)           # classifier prompt in / label out
ROUTER_LATENCY_MS = 45.0
BATCH_DISCOUNT = 0.50              # Anthropic / OpenAI Batch API
ASYNC_ENDPOINTS = frozenset({"nightly_report"})   # excluded from the latency gate (async SLA)
DEDUP_WINDOW_S = 600.0
PRUNE_RATIO = 0.62
JUDGES = ("claude-sonnet-4-5", "gpt-5")

GATES = OrderedDict([
    ("schema_gate", {"metric": "schema_valid_pct", "op": ">=", "threshold": 99.5}),
    ("quality_gate", {"metric": "quality_parity_pct", "op": ">=", "threshold": 98.0}),
    ("latency_gate", {"metric": "p95_latency_delta_pct", "op": "<=", "threshold": 10.0}),
    ("cpk_gate", {"metric": "cpk_savings_pct", "op": ">=", "threshold": 15.0}),
])

# --------------------------------------------------------------------------- #
# Candidate recipes (Baseline + 7). Tiers 1-3 are cumulative; Tier 4 is the
# deliberately naive swap that the eval gate is expected to reject.
# --------------------------------------------------------------------------- #

RECIPES = [
    {"id": "baseline", "tier": 0, "short": "Baseline",
     "name": {"ko": "베이스라인 (Sonnet · 캐시 없음)", "en": "Baseline (Sonnet · no cache)"},
     "desc": {"ko": "현재 프로덕션 구성 그대로 재생", "en": "Current production configuration, replayed as-is"},
     "cfg": {}},
    {"id": "t1_cache", "tier": 1, "short": "T1 Cache",
     "name": {"ko": "T1 · 프리픽스 재정렬 + TTL 검증 캐시", "en": "T1 · Prefix Reorder + TTL-Verified Cache"},
     "desc": {"ko": "정적 프롬프트를 앞으로, 엔드포인트별 TTL 시뮬레이터가 승인한 캐시 정책만 적용",
              "en": "Static prefix first; only cache policies the TTL simulator approves per endpoint"},
     "cfg": {"cache": True}},
    {"id": "t1_filter", "tier": 1, "short": "T1 +Filter",
     "name": {"ko": "T1 · + 인사말 필터 & 중복 제거", "en": "T1 · + Phatic Filter & Dedup"},
     "desc": {"ko": "\"감사합니다\"·\"ok\" 템플릿 응답, 10분 내 동일 질문은 응답 캐시",
              "en": "Template replies for \"thanks\"/\"ok\"; identical questions within 10 min served from response cache"},
     "cfg": {"cache": True, "filter": True}},
    {"id": "t2_schema", "tier": 2, "short": "T2 Schema",
     "name": {"ko": "T2 · + Strict JSON 스키마 & max_tokens", "en": "T2 · + Strict JSON Schema & max_tokens"},
     "desc": {"ko": "구조화 출력 강제, 장황한 서술 제거", "en": "Enforced structured output, verbose prose removed"},
     "cfg": {"cache": True, "filter": True, "schema_cap": True}},
    {"id": "t2_prune", "tier": 2, "short": "T2 +Prune",
     "name": {"ko": "T2 · + RAG 컨텍스트 정리 & 야간 Batch API", "en": "T2 · + RAG Context Pruning & Nightly Batch API"},
     "desc": {"ko": "RAG 청크 38% 축소, 야간 리포트는 50% 할인 Batch API",
              "en": "38% fewer RAG chunk tokens; nightly reports moved to 50%-off Batch API"},
     "cfg": {"cache": True, "filter": True, "schema_cap": True, "prune": True, "batch_async": True}},
    {"id": "t3_router", "tier": 3, "short": "T3 Router",
     "name": {"ko": "T3 · 신뢰도 라우터 (Haiku) + 자동 승급", "en": "T3 · Confidence Router (Haiku) + Auto-Escalation"},
     "desc": {"ko": "단순 요청은 Haiku, 불확실·스키마 실패 시 Sonnet으로 자동 재시도",
              "en": "Simple traffic to Haiku; uncertain or schema-failing answers retried on Sonnet"},
     "cfg": {"cache": True, "filter": True, "schema_cap": True, "prune": True, "batch_async": True,
             "router": 0.45, "router_endpoints": ["support_agent", "rag_search"]}},
    {"id": "t3_cascade", "tier": 3, "short": "T3 Cascade",
     "name": {"ko": "T3 · 공격적 캐스케이드 (Haiku 우선)", "en": "T3 · Aggressive Cascade (Haiku-first)"},
     "desc": {"ko": "라우팅 임계값 상향 + 야간 리포트까지 Haiku 우선",
              "en": "Higher routing threshold; nightly reports Haiku-first too"},
     "cfg": {"cache": True, "filter": True, "schema_cap": True, "prune": True, "batch_async": True,
             "router": 0.58, "selfcheck_margin": 0.0,
             "router_endpoints": ["support_agent", "rag_search", "nightly_report"]}},
    {"id": "t4_naive_swap", "tier": 4, "short": "Naive Mini Swap",
     "name": {"ko": "T4 · 단순 모델 교체 (전량 GPT-mini)", "en": "T4 · Naive Mini Swap (100% GPT-mini)"},
     "desc": {"ko": "평가 없이 모든 트래픽을 저가 모델로 교체 — 흔한 실수",
              "en": "Swap all traffic to a budget model with no eval — the common mistake"},
     "cfg": {"swap": "gpt-5-mini"}},
]

TIER_LABELS = {
    0: {"ko": "기준", "en": "Reference"},
    1: {"ko": "Tier 1 · 무손실 배관", "en": "Tier 1 · Plumbing"},
    2: {"ko": "Tier 2 · 구조 효율화", "en": "Tier 2 · Structural"},
    3: {"ko": "Tier 3 · 스마트 라우팅", "en": "Tier 3 · Smart Routing"},
    4: {"ko": "Tier 4 · 모델 교체", "en": "Tier 4 · Model Swap"},
}

ENDPOINT_SCHEMAS = {
    "support_agent": {
        "type": "object", "required": ["answer", "intent", "escalate"],
        "properties": {
            "answer": {"type": "string", "minLength": 1},
            "intent": {"type": "string", "enum": ["billing", "refund", "account", "bug", "how_to", "smalltalk", "other"]},
            "escalate": {"type": "boolean"},
        },
    },
    "rag_search": {
        "type": "object", "required": ["answer", "citations"],
        "properties": {
            "answer": {"type": "string", "minLength": 1},
            "citations": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        },
    },
}

PHATIC_RE = re.compile(
    r"^\s*(감사합니다|감사해요|고마워요|고맙습니다|네+|넵|넹|ㅇㅋ|오케이|알겠습니다|좋아요|확인했습니다|"
    r"thanks|thank you|thx|ty|ok|okay|got it|great|cool|perfect)\b",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #

def _u(*parts):
    """Deterministic uniform [0, 1) from a SHA-256 of the parts."""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return int(h[:13], 16) / float(16 ** 13)


def is_phatic(text):
    """Cheap pre-filter: very short courtesy messages."""
    if not isinstance(text, str):
        return False
    t = text.strip()
    return 0 < len(t) <= 24 and bool(PHATIC_RE.match(t))


def normalize_text(text):
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def loss_probability(model, complexity):
    """Calibrated probability that a judge prefers the baseline (Sonnet) answer."""
    tier = MODELS[model]["tier"]
    c = max(0.0, min(1.0, float(complexity)))
    if model == BASELINE_MODEL:
        return 0.0
    if model == "gpt-5-mini":
        return 0.0 if c < 0.18 else 0.18 * ((c - 0.18) / 0.82) ** 1.15
    if tier == "budget":
        return 0.0 if c < 0.42 else 0.80 * ((c - 0.42) / 0.58) ** 1.6
    return 0.01 * c


def p95_delta(base, cand):
    return ((cand - base) / base * 100.0) if base else 0.0


# --------------------------------------------------------------------------- #
# Strict JSON schema validator (subset: type, required, properties, enum,
# items, minItems, maxItems, minLength, maxLength, pattern, minimum, maximum,
# additionalProperties=false).
# --------------------------------------------------------------------------- #

_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool,
    "integer": int, "number": (int, float), "null": type(None),
}


def validate_schema(value, schema, path="$"):
    """Return a list of error strings (empty == valid)."""
    errs = []
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        ok = False
        for tt in types:
            py = _TYPES[tt]
            if tt in ("integer", "number") and isinstance(value, bool):
                continue
            if isinstance(value, py):
                ok = True
                break
        if not ok:
            return ["%s: expected %s, got %s" % (path, t, type(value).__name__)]
    if "enum" in schema and value not in schema["enum"]:
        errs.append("%s: %r not in enum" % (path, value))
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errs.append("%s: shorter than %d" % (path, schema["minLength"]))
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errs.append("%s: longer than %d" % (path, schema["maxLength"]))
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errs.append("%s: does not match pattern" % path)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errs.append("%s: below minimum" % path)
        if "maximum" in schema and value > schema["maximum"]:
            errs.append("%s: above maximum" % path)
    if isinstance(value, dict):
        for k in schema.get("required", []):
            if k not in value:
                errs.append("%s: missing required key %r" % (path, k))
        props = schema.get("properties", {})
        for k, v in value.items():
            if k in props:
                errs.extend(validate_schema(v, props[k], "%s.%s" % (path, k)))
            elif schema.get("additionalProperties") is False:
                errs.append("%s: unexpected key %r" % (path, k))
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errs.append("%s: fewer than %d items" % (path, schema["minItems"]))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errs.append("%s: more than %d items" % (path, schema["maxItems"]))
        if "items" in schema:
            for i, v in enumerate(value):
                errs.extend(validate_schema(v, schema["items"], "%s[%d]" % (path, i)))
    return errs


def parse_json_output(text):
    """Parse a model output as JSON, tolerating a ```json fenced block."""
    if not isinstance(text, str):
        return None
    s = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", s, re.DOTALL)
    if m:
        s = m.group(1)
    try:
        return json.loads(s)
    except ValueError:
        return None


def check_output_schema(text, schema):
    obj = parse_json_output(text)
    if obj is None:
        return False, ["not valid JSON"]
    errs = validate_schema(obj, schema)
    return not errs, errs


# --------------------------------------------------------------------------- #
# Gates & Pareto
# --------------------------------------------------------------------------- #

def evaluate_gates(metrics, gates=GATES):
    out = OrderedDict()
    for name, g in gates.items():
        v = metrics.get(g["metric"])
        if v is None:
            passed = True  # metric not applicable (e.g. no JSON endpoints)
        elif g["op"] == ">=":
            passed = v >= g["threshold"] - 1e-9
        else:
            passed = v <= g["threshold"] + 1e-9
        out[name] = OrderedDict([("metric", g["metric"]), ("value", v), ("op", g["op"]),
                                 ("threshold", g["threshold"]), ("passed", passed)])
    return out


def pareto_frontier(points):
    """Non-dominated points minimizing ``cpk`` and maximizing ``parity``.

    ``points`` is a list of dicts with ``id``, ``cpk``, ``parity``. Returns ids
    sorted by ascending cost.
    """
    front = []
    for p in points:
        dominated = False
        for q in points:
            if q is p:
                continue
            if (q["cpk"] <= p["cpk"] and q["parity"] >= p["parity"]
                    and (q["cpk"] < p["cpk"] or q["parity"] > p["parity"])):
                dominated = True
                break
        if not dominated:
            front.append(p)
    front.sort(key=lambda p: (p["cpk"], -p["parity"]))
    return [p["id"] for p in front]


def select_winners(results, balanced_min_parity=99.0):
    """Pick Conservative / Balanced / Aggressive among Green-Zone frontier recipes."""
    green = [r for r in results if r["id"] != "baseline" and r["all_gates_passed"]]
    pts = [{"id": r["id"], "cpk": r["metrics"]["cpk_usd"], "parity": r["metrics"]["quality_parity_pct"]}
           for r in green]
    front = pareto_frontier(pts)
    winners = OrderedDict([("conservative", None), ("balanced", None), ("aggressive", None)])
    if not front:
        return winners, front
    by_id = {p["id"]: p for p in pts}
    fp = [by_id[i] for i in front]
    winners["aggressive"] = min(fp, key=lambda p: (p["cpk"], -p["parity"]))["id"]
    winners["conservative"] = max(fp, key=lambda p: (p["parity"], -p["cpk"]))["id"]
    middle = [p for p in fp if p["id"] not in (winners["aggressive"], winners["conservative"])]
    eligible = [p for p in middle if p["parity"] >= balanced_min_parity]
    if eligible:
        winners["balanced"] = min(eligible, key=lambda p: p["cpk"])["id"]
    elif middle:
        winners["balanced"] = middle[len(middle) // 2]["id"]
    else:
        winners["balanced"] = winners["conservative"] if len(fp) == 1 else winners["aggressive"]
    return winners, front


# --------------------------------------------------------------------------- #
# Shared aggregation
# --------------------------------------------------------------------------- #

def aggregate(per_trace, baseline_p95=None, baseline_cpk=None):
    n = len(per_trace)
    cost = sum(r["cost_usd"] for r in per_trace)
    cpk = cost / n * 1000.0 if n else 0.0
    lat = [r["latency_ms"] for r in per_trace if r["latency_counted"]]
    json_rows = [r for r in per_trace if r["schema_valid"] is not None]
    verdicts = [v for r in per_trace for v in r["verdicts"]]
    wins, ties, losses = verdicts.count("win"), verdicts.count("tie"), verdicts.count("loss")
    p95 = percentile(lat, 95) if lat else 0.0
    bd = OrderedDict((k, 0.0) for k in ("input", "cache_write", "cache_read", "output", "router", "retry"))
    for r in per_trace:
        for k, v in r["cost_breakdown"].items():
            bd[k] += v
    routes = OrderedDict()
    for r in per_trace:
        routes[r["route"]] = routes.get(r["route"], 0) + 1
    hits = sum(r.get("cache_hits", 0) for r in per_trace)
    attempts = sum(r.get("model_calls", 0) for r in per_trace)
    m = OrderedDict([
        ("requests", n),
        ("total_cost_usd", cost),
        ("cpk_usd", cpk),
        ("cpk_savings_pct", (baseline_cpk - cpk) / baseline_cpk * 100.0 if baseline_cpk else 0.0),
        ("quality_parity_pct", 100.0 * (wins + ties) / len(verdicts) if verdicts else 100.0),
        ("judgments", OrderedDict([("win", wins), ("tie", ties), ("loss", losses), ("total", len(verdicts))])),
        ("schema_valid_pct", 100.0 * sum(r["schema_valid"] for r in json_rows) / len(json_rows) if json_rows else None),
        ("schema_checked", len(json_rows)),
        ("p50_latency_ms", percentile(lat, 50) if lat else 0.0),
        ("p95_latency_ms", p95),
        ("p95_latency_delta_pct", p95_delta(baseline_p95, p95) if baseline_p95 else 0.0),
        ("route_mix", routes),
        ("cache_hit_rate_pct", 100.0 * hits / attempts if attempts else 0.0),
        ("cost_breakdown_per_1k", OrderedDict((k, v / n * 1000.0 if n else 0.0) for k, v in bd.items())),
    ])
    return m


def _attach(results, mode, workload, ttl):
    base = results[0]
    for r in results:
        r["gates"] = evaluate_gates(r["metrics"])
        r["all_gates_passed"] = all(g["passed"] for g in r["gates"].values())
        if r["id"] == "baseline":
            r["status"] = "reference"
        else:
            r["status"] = "pass" if r["all_gates_passed"] else "fail"
            r["failed_gates"] = [k for k, g in r["gates"].items() if not g["passed"]]
    winners, front = select_winners(results)
    monthly = workload.get("monthly_requests", 400000)
    b_cpk = base["metrics"]["cpk_usd"]
    for r in results:
        r["metrics"]["monthly_cost_usd"] = r["metrics"]["cpk_usd"] * monthly / 1000.0
        r["metrics"]["monthly_savings_usd"] = (b_cpk - r["metrics"]["cpk_usd"]) * monthly / 1000.0
        r["on_frontier"] = r["id"] in front
        r["winner_role"] = next((k for k, v in winners.items() if v == r["id"]), None)
    return OrderedDict([
        ("mode", mode),
        ("label", "simulated" if mode == "simulate" else "live"),
        ("generated_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        ("workload", workload),
        ("gates", GATES),
        ("models", MODELS),
        ("ttl_analysis", ttl),
        ("recipes", results),
        ("pareto_frontier", front),
        ("winners", winners),
        ("recommended", winners.get("balanced")),
    ])


# --------------------------------------------------------------------------- #
# TTL analysis per endpoint (frontier model, full endpoint stream)
# --------------------------------------------------------------------------- #

def _sorted_traces(traces):
    rows = []
    for i, t in enumerate(traces):
        r = dict(t)
        r["_t"] = parse_timestamp(t.get("timestamp", t.get("ts")))
        r["_i"] = i
        rows.append(r)
    rows.sort(key=lambda r: (r["_t"], r["_i"]))
    return rows


def ttl_analysis(traces, model=BASELINE_MODEL, monthly_by_endpoint=None):
    rows = _sorted_traces(traces)
    by_ep = OrderedDict()
    for r in rows:
        by_ep.setdefault(r["endpoint"], []).append(r)
    spec = MODELS[model]
    card = dict(ttl_simulator.RATE_CARDS[spec["provider"]])
    card["min_cacheable_tokens"] = spec["min_cache"]
    out = OrderedDict()
    for ep, rs in by_ep.items():
        static = int(round(sum(r["static_prefix_tokens"] for r in rs) / len(rs)))
        out[ep] = ttl_simulator.simulate(
            [r["_t"] for r in rs], static, [r["dynamic_tokens"] for r in rs],
            provider=spec["provider"], input_price_per_mtok=spec["input"], endpoint=ep, rate_card=card,
            monthly_requests=(monthly_by_endpoint or {}).get(ep))
    return out


# --------------------------------------------------------------------------- #
# Simulate mode
# --------------------------------------------------------------------------- #

def _plan_trace(t, recipe, seen):
    """Decide how a trace is served under a recipe (no cache state yet)."""
    cfg = recipe["cfg"]
    rid, tid, ep = recipe["id"], t["trace_id"], t["endpoint"]
    plan = {"served_by": "model", "attempts": [], "route": "frontier", "router": False}
    if cfg.get("filter"):
        if is_phatic(t.get("input")):
            plan.update(served_by="template", route="filtered")
            return plan
        key = (ep, normalize_text(t.get("input")))
        prev = seen.get(key)
        if prev is not None and t["_t"] - prev <= DEDUP_WINDOW_S:
            plan.update(served_by="dedup", route="filtered")
            return plan
        seen[key] = t["_t"]
    c = float(t.get("complexity", 0.5))
    if cfg.get("swap"):
        plan["attempts"] = [cfg["swap"]]
        plan["route"] = "swap"
        return plan
    if cfg.get("router") is not None and ep in cfg.get("router_endpoints", ()):
        plan["router"] = True
        c_hat = c + (_u(tid, "router-noise") - 0.5) * 0.16
        if c_hat < cfg["router"]:
            p = loss_probability(BUDGET_MODEL, c)
            schema_bad = (t.get("requires_json") and not cfg.get("schema_cap")
                          and _u(tid, "schema", BUDGET_MODEL) < MODELS[BUDGET_MODEL]["schema_fail"])
            # Self-check verifier: low-confidence drafts near the routing boundary, or drafts
            # whose estimated loss risk is high, are retried on the frontier model.
            low_conf = c + (_u(tid, "selfcheck-noise") - 0.5) * 0.12 > cfg["router"] - cfg.get("selfcheck_margin", 0.06)
            if schema_bad or low_conf or _u(tid, "escalate") < min(0.97, p * 2.2):
                plan["attempts"] = [BUDGET_MODEL, BASELINE_MODEL]
                plan["route"] = "escalated"
            else:
                plan["attempts"] = [BUDGET_MODEL]
                plan["route"] = "budget"
            return plan
    plan["attempts"] = [BASELINE_MODEL]
    return plan


def _cache_policy(recipe, ep, model, ttl):
    spec = MODELS[model]
    if spec["provider"] == "openai":
        return "ephemeral_5m"            # OpenAI caches automatically (write 1.0x, read 0.5x)
    if recipe["cfg"].get("cache") and ep in ttl:
        return ttl[ep]["recommended_policy"]
    return "no_cache"


def simulate_recipe(traces, recipe, ttl, rows=None):
    rows = rows or _sorted_traces(traces)
    cfg = recipe["cfg"]
    rid = recipe["id"]
    seen = {}
    plans = [_plan_trace(t, recipe, seen) for t in rows]

    # Token shapes per trace
    shapes = []
    for t in rows:
        S = int(t["static_prefix_tokens"])
        D = int(t["dynamic_tokens"])
        if cfg.get("prune") and t["endpoint"] == "rag_search":
            D = int(round(D * PRUNE_RATIO))
        O = int(t["output_tokens"])
        if cfg.get("schema_cap"):
            O = int(t.get("essential_output_tokens", O))
        shapes.append((S, D, O))

    # Exact cache replay per (endpoint, model) stream
    streams = OrderedDict()
    for idx, (t, plan) in enumerate(zip(rows, plans)):
        for a, model in enumerate(plan["attempts"]):
            streams.setdefault((t["endpoint"], model), []).append((idx, a))
    event_of = {}
    for (ep, model), items in streams.items():
        spec = MODELS[model]
        policy = _cache_policy(recipe, ep, model, ttl)
        card = dict(ttl_simulator.RATE_CARDS[spec["provider"]])
        card["min_cacheable_tokens"] = spec["min_cache"]
        ts = [rows[i]["_t"] + 0.001 * a for i, a in items]   # escalation retry lands just after
        statics = [shapes[i][0] for i, _ in items]
        S = int(round(sum(statics) / len(statics)))
        rep = ttl_simulator.replay(ts, S, [shapes[i][1] for i, _ in items], policy,
                                   provider=spec["provider"], rate_card=card)
        for (i, a), ev in zip(items, rep["events"]):
            event_of[(i, a)] = (ev, policy, card)

    per = []
    for idx, (t, plan) in enumerate(zip(rows, plans)):
        tid, ep = t["trace_id"], t["endpoint"]
        S, D, O = shapes[idx]
        c = float(t.get("complexity", 0.5))
        bd = OrderedDict((k, 0.0) for k in ("input", "cache_write", "cache_read", "output", "router", "retry"))
        mult = BATCH_DISCOUNT if (cfg.get("batch_async") and ep in ASYNC_ENDPOINTS) else 1.0
        latency = 0.0
        hits = 0
        in_tok = out_tok = 0
        schema_valid = None
        final_model = None

        if plan["served_by"] == "template":
            latency = 25.0
            final_model = "template"
        elif plan["served_by"] == "dedup":
            latency = 35.0
            final_model = "response-cache"
        else:
            if plan["router"]:
                rp = MODELS[ROUTER_MODEL]
                bd["router"] += (ROUTER_TOKENS[0] * rp["input"] + ROUTER_TOKENS[1] * rp["output"]) / 1e6
                latency += ROUTER_LATENCY_MS
            for a, model in enumerate(plan["attempts"]):
                spec = MODELS[model]
                ev, policy, card = event_of[(idx, a)]
                pin, pout = spec["input"] / 1e6 * mult, spec["output"] / 1e6 * mult
                k = "retry" if a < len(plan["attempts"]) - 1 else None
                if ev == "hit":
                    parts = {"cache_read": S * card["read"] * pin, "input": D * pin}
                    hits += 1
                elif ev == "write":
                    parts = {"cache_write": S * card["write"][policy] * pin, "input": D * pin}
                else:
                    parts = {"input": (S + D) * pin}
                parts["output"] = O * pout
                for pk, pv in parts.items():
                    bd[k or pk] += pv
                in_tok += S + D
                out_tok += O
                base_l = float(t["latency_ms"]) * spec["latency"]
                prefill = 0.35 * (1.0 - (0.85 * S / float(S + D) if ev == "hit" else 0.0))
                decode = 0.65 * (O / float(t["output_tokens"]) if t["output_tokens"] else 1.0)
                latency += base_l * (prefill + decode)
                final_model = model
            if t.get("requires_json"):
                if cfg.get("schema_cap"):
                    schema_valid = True
                else:
                    schema_valid = _u(tid, "schema", final_model) >= MODELS[final_model]["schema_fail"]

        if t.get("requires_json") and schema_valid is None:
            schema_valid = True  # template / cached replies are emitted from validated JSON templates

        # Quality: 2 judges x 2 positions
        if plan["served_by"] == "template":
            p_loss = 1.0 if "?" in (t.get("input") or "") else 0.0
            p_win = 0.0
        elif plan["served_by"] == "dedup":
            p_loss, p_win = 0.0, 0.0
        else:
            p_loss = loss_probability(final_model, c)
            if cfg.get("schema_cap") and c > 0.82:
                p_loss += 0.06
            if cfg.get("prune") and ep == "rag_search" and c > 0.70:
                p_loss += 0.05
            changed = final_model != BASELINE_MODEL or cfg.get("schema_cap")
            p_win = 0.06 if changed and c < 0.5 else 0.0
        verdicts = []
        annotated = (t.get("judge_annotations") or {}).get(rid)
        if rid != "baseline" and annotated:
            # Audited traces carry their recorded dual-judge verdicts; replay them verbatim.
            verdicts = list(annotated)
        elif rid != "baseline":
            for j in JUDGES:
                for pos in ("AB", "BA"):
                    # Common random numbers across recipes: a riskier recipe can only add losses.
                    u = _u(tid, "judge", j, pos)
                    verdicts.append("loss" if u < p_loss else ("win" if u > 1.0 - p_win else "tie"))

        per.append(OrderedDict([
            ("trace_id", tid), ("endpoint", ep), ("served_by", plan["served_by"]), ("route", plan["route"]),
            ("model", final_model), ("model_calls", len(plan["attempts"])), ("cache_hits", hits),
            ("input_tokens", in_tok), ("output_tokens", out_tok),
            ("cost_usd", sum(bd.values())), ("cost_breakdown", bd),
            ("latency_ms", round(latency, 1)), ("latency_counted", ep not in ASYNC_ENDPOINTS),
            ("schema_valid", schema_valid), ("verdicts", verdicts),
        ]))
    return per


def run_simulate(traces, recipes=RECIPES, workload=None):
    workload = OrderedDict(workload or {})
    workload.setdefault("monthly_requests", 400000)
    rows = _sorted_traces(traces)
    counts = OrderedDict()
    for r in rows:
        counts[r["endpoint"]] = counts.get(r["endpoint"], 0) + 1
    monthly_by_ep = OrderedDict((ep, workload["monthly_requests"] * n / float(len(rows))) for ep, n in counts.items())
    workload["monthly_requests_by_endpoint"] = monthly_by_ep
    workload["traces"] = len(rows)
    ttl = ttl_analysis(traces, monthly_by_endpoint=monthly_by_ep)

    results = []
    base_p95 = base_cpk = None
    for rec in recipes:
        per = simulate_recipe(traces, rec, ttl, rows)
        m = aggregate(per, base_p95, base_cpk)
        if rec["id"] == "baseline":
            base_p95, base_cpk = m["p95_latency_ms"], m["cpk_usd"]
            m["p95_latency_delta_pct"] = 0.0
            m["cpk_savings_pct"] = 0.0
            m["quality_parity_pct"] = 100.0
        results.append(OrderedDict([
            ("id", rec["id"]), ("tier", rec["tier"]), ("short", rec["short"]), ("name", rec["name"]),
            ("desc", rec["desc"]), ("cfg", rec["cfg"]), ("metrics", m), ("per_trace", per),
        ]))
    return _attach(results, "simulate", workload, ttl)


# --------------------------------------------------------------------------- #
# Live mode (stdlib urllib)
# --------------------------------------------------------------------------- #

class HTTPError(RuntimeError):
    def __init__(self, status, body):
        RuntimeError.__init__(self, "HTTP %s: %s" % (status, body[:300]))
        self.status = status


def urllib_post(url, headers, payload, timeout=120):
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    req.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise HTTPError(e.code, e.read().decode("utf-8", "replace"))


JUDGE_SCHEMA = {
    "type": "object", "required": ["winner", "rationale"],
    "properties": {"winner": {"type": "string", "enum": ["A", "B", "tie"]}, "rationale": {"type": "string"}},
}

JUDGE_PROMPT = (
    "You are a strict QA judge for a B2B customer-support / RAG assistant.\n"
    "Rubric: factual correctness vs. the user request, policy compliance, completeness of the actionable "
    "answer, and output-contract compliance. Ignore length and style unless they hurt usefulness.\n"
    "If both answers are equally acceptable, answer \"tie\".\n\n"
    "USER REQUEST:\n{request}\n\nANSWER A:\n{a}\n\nANSWER B:\n{b}\n\n"
    "Respond with ONLY a JSON object: {{\"winner\": \"A\"|\"B\"|\"tie\", \"rationale\": \"<one sentence>\"}}"
)


class LiveRunner:
    """Real HTTP execution with retries, usage-based costing and dual judging."""

    def __init__(self, post=urllib_post, env=None, max_retries=2, sleep=time.sleep, clock=time.monotonic):
        self.post = post
        self.env = env if env is not None else os.environ
        self.max_retries = max_retries
        self.sleep = sleep
        self.clock = clock

    # -------------------------------------------------------------- calls
    def call(self, model, system, user, max_tokens=1024, cache=False):
        """Return dict(text, usage, latency_ms, retries, cost_usd, breakdown)."""
        spec = MODELS[model]
        retries = 0
        while True:
            start = self.clock()
            try:
                if spec["provider"] == "anthropic":
                    key = self.env.get("ANTHROPIC_API_KEY")
                    if not key:
                        raise RuntimeError("ANTHROPIC_API_KEY not set")
                    sys_block = {"type": "text", "text": system or "."}
                    if cache:
                        sys_block["cache_control"] = {"type": "ephemeral"}
                    data = self.post("https://api.anthropic.com/v1/messages",
                                     {"x-api-key": key, "anthropic-version": "2023-06-01"},
                                     {"model": model, "max_tokens": max_tokens, "system": [sys_block],
                                      "messages": [{"role": "user", "content": user}]})
                    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
                    u = data.get("usage", {})
                    usage = {"input": u.get("input_tokens", 0), "output": u.get("output_tokens", 0),
                             "cache_write": u.get("cache_creation_input_tokens", 0) or 0,
                             "cache_read": u.get("cache_read_input_tokens", 0) or 0}
                else:
                    key = self.env.get("OPENAI_API_KEY")
                    if not key:
                        raise RuntimeError("OPENAI_API_KEY not set")
                    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
                    data = self.post("https://api.openai.com/v1/chat/completions",
                                     {"authorization": "Bearer " + key},
                                     {"model": model, "messages": msgs, "max_completion_tokens": max_tokens})
                    text = data["choices"][0]["message"].get("content") or ""
                    u = data.get("usage", {})
                    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
                    usage = {"input": u.get("prompt_tokens", 0) - cached, "output": u.get("completion_tokens", 0),
                             "cache_write": 0, "cache_read": cached}
                break
            except HTTPError as e:
                if e.status in (429, 500, 502, 503, 529) and retries < self.max_retries:
                    retries += 1
                    self.sleep(min(8.0, 2.0 ** retries))
                    continue
                raise
        latency = (self.clock() - start) * 1000.0
        card = ttl_simulator.RATE_CARDS[spec["provider"]]
        pin, pout = spec["input"] / 1e6, spec["output"] / 1e6
        bd = OrderedDict([
            ("input", usage["input"] * pin),
            ("cache_write", usage["cache_write"] * card["write"]["ephemeral_5m"] * pin),
            ("cache_read", usage["cache_read"] * card["read"] * pin),
            ("output", usage["output"] * pout),
            ("router", 0.0), ("retry", 0.0),
        ])
        return {"text": text, "usage": usage, "latency_ms": latency, "retries": retries,
                "cost_usd": sum(bd.values()), "breakdown": bd}

    def judge(self, request, baseline, candidate):
        """Two judges x two positions -> list of 4 candidate verdicts + rationales."""
        if normalize_text(baseline) == normalize_text(candidate):
            return ["tie"] * 4, ["identical output"], 0.0
        verdicts, notes, cost = [], [], 0.0
        for j in JUDGES:
            for pos in ("AB", "BA"):
                a, b = (baseline, candidate) if pos == "AB" else (candidate, baseline)
                r = self.call(j, "", JUDGE_PROMPT.format(request=request, a=a, b=b), max_tokens=200)
                cost += r["cost_usd"]
                obj = parse_json_output(r["text"])
                if obj is None or validate_schema(obj, JUDGE_SCHEMA):
                    verdicts.append("loss")  # unparseable judge output is counted conservatively
                    notes.append("%s/%s: invalid judge JSON" % (j, pos))
                    continue
                cand_letter = "B" if pos == "AB" else "A"
                w = obj["winner"]
                verdicts.append("tie" if w == "tie" else ("win" if w == cand_letter else "loss"))
                notes.append("%s/%s: %s" % (j, pos, obj["rationale"]))
        return verdicts, notes, cost

    # -------------------------------------------------------------- recipes
    def run_trace(self, t, recipe, seen):
        cfg = recipe["cfg"]
        ep = t["endpoint"]
        user = t.get("input") or ""
        if t.get("context"):
            ctx = t["context"]
            if cfg.get("prune") and ep == "rag_search" and isinstance(ctx, list):
                ctx = ctx[:max(1, int(round(len(ctx) * PRUNE_RATIO)))]
            user = "CONTEXT:\n%s\n\nQUESTION:\n%s" % (ctx if isinstance(ctx, str) else "\n---\n".join(ctx), user)
        system = t.get("system") or ""
        schema = t.get("output_schema") or ENDPOINT_SCHEMAS.get(ep)
        if t.get("requires_json") and schema and cfg.get("schema_cap"):
            system += "\n\nReturn ONLY JSON matching this schema:\n" + json.dumps(schema)
        max_tokens = int(t.get("essential_output_tokens", 512) * 1.3) if cfg.get("schema_cap") else 1024

        plan = _plan_trace(t, recipe, seen)
        bd = OrderedDict((k, 0.0) for k in ("input", "cache_write", "cache_read", "output", "router", "retry"))
        latency, text, hits, model_calls = 0.0, "", 0, 0
        if plan["served_by"] == "template":
            text, latency = json.dumps({"answer": "도움이 되어 기쁩니다! / Glad to help!", "intent": "smalltalk",
                                        "escalate": False}, ensure_ascii=False), 25.0
        elif plan["served_by"] == "dedup":
            text, latency = seen.get(("resp", ep, normalize_text(t.get("input"))), ""), 35.0
        else:
            if plan["router"]:
                r = self.call(ROUTER_MODEL, "Classify difficulty as SIMPLE or COMPLEX. Reply with one word.",
                              t.get("input") or "", max_tokens=3)
                bd["router"] += r["cost_usd"]
                latency += r["latency_ms"]
                if "COMPLEX" in r["text"].upper():
                    plan["attempts"] = [BASELINE_MODEL]
                    plan["route"] = "frontier"
                else:
                    plan["attempts"] = [BUDGET_MODEL]
                    plan["route"] = "budget"
            attempts = list(plan["attempts"])
            i = 0
            while i < len(attempts):
                model = attempts[i]
                r = self.call(model, system, user, max_tokens=max_tokens, cache=bool(cfg.get("cache")))
                model_calls += 1
                hits += 1 if r["usage"]["cache_read"] else 0
                latency += r["latency_ms"]
                for k, v in r["breakdown"].items():
                    bd[k] += v
                text = r["text"]
                ok = True
                if t.get("requires_json") and schema:
                    ok, _ = check_output_schema(text, schema)
                if not ok and model == BUDGET_MODEL and BASELINE_MODEL not in attempts:
                    for k in ("input", "cache_write", "cache_read", "output"):
                        bd["retry"] += bd[k]
                        bd[k] = 0.0
                    attempts.append(BASELINE_MODEL)
                    plan["route"] = "escalated"
                i += 1
            if cfg.get("filter"):
                seen[("resp", ep, normalize_text(t.get("input")))] = text
        schema_valid = None
        if t.get("requires_json") and schema:
            schema_valid, _ = check_output_schema(text, schema)
        return plan, text, bd, latency, hits, model_calls, schema_valid

    def run(self, traces, recipes=RECIPES, workload=None, limit=None):
        workload = OrderedDict(workload or {})
        workload.setdefault("monthly_requests", 400000)
        rows = _sorted_traces(traces)[: limit or None]
        workload["traces"] = len(rows)
        ttl = ttl_analysis([{k: v for k, v in r.items() if not k.startswith("_")} for r in rows])
        baseline_out = {}
        results, base_p95, base_cpk = [], None, None
        for rec in recipes:
            seen, per = {}, []
            for t in rows:
                if rec["id"] == "baseline" and t.get("output"):
                    spec = MODELS[BASELINE_MODEL]
                    text = t["output"]
                    cost = ((t["static_prefix_tokens"] + t["dynamic_tokens"]) * spec["input"]
                            + t["output_tokens"] * spec["output"]) / 1e6
                    bd = OrderedDict([("input", cost), ("cache_write", 0.0), ("cache_read", 0.0), ("output", 0.0),
                                      ("router", 0.0), ("retry", 0.0)])
                    plan = {"served_by": "recorded", "route": "frontier"}
                    latency, hits, calls = float(t["latency_ms"]), 0, 0
                    schema = ENDPOINT_SCHEMAS.get(t["endpoint"])
                    sv = check_output_schema(text, schema)[0] if (t.get("requires_json") and schema) else None
                else:
                    plan, text, bd, latency, hits, calls, sv = self.run_trace(t, rec, seen)
                verdicts = []
                if rec["id"] == "baseline":
                    baseline_out[t["trace_id"]] = text
                else:
                    verdicts, _notes, jcost = self.judge(t.get("input") or "", baseline_out.get(t["trace_id"], ""), text)
                per.append(OrderedDict([
                    ("trace_id", t["trace_id"]), ("endpoint", t["endpoint"]), ("served_by", plan["served_by"]),
                    ("route", plan["route"]), ("model", None), ("model_calls", calls), ("cache_hits", hits),
                    ("cost_usd", sum(bd.values())), ("cost_breakdown", bd), ("latency_ms", round(latency, 1)),
                    ("latency_counted", t["endpoint"] not in ASYNC_ENDPOINTS), ("schema_valid", sv),
                    ("verdicts", verdicts), ("output", text),
                ]))
            m = aggregate(per, base_p95, base_cpk)
            if rec["id"] == "baseline":
                base_p95, base_cpk = m["p95_latency_ms"], m["cpk_usd"]
                m["p95_latency_delta_pct"], m["cpk_savings_pct"], m["quality_parity_pct"] = 0.0, 0.0, 100.0
            results.append(OrderedDict([("id", rec["id"]), ("tier", rec["tier"]), ("short", rec["short"]),
                                        ("name", rec["name"]), ("desc", rec["desc"]), ("cfg", rec["cfg"]),
                                        ("metrics", m), ("per_trace", per)]))
        return _attach(results, "live", workload, ttl)


# --------------------------------------------------------------------------- #
# Public entry points + CLI
# --------------------------------------------------------------------------- #

def run(traces, mode="simulate", workload=None, limit=None, runner=None):
    if mode == "simulate":
        return run_simulate(traces[: limit or None] if limit else traces, workload=workload)
    if mode == "live":
        return (runner or LiveRunner()).run(traces, workload=workload, limit=limit)
    raise ValueError("mode must be 'simulate' or 'live'")


def summarize(result):
    lines = ["mode=%s  traces=%d  recommended=%s" % (result["label"], result["workload"]["traces"],
                                                    result["recommended"])]
    lines.append("%-16s %9s %8s %8s %8s %8s  %s" % ("recipe", "CPK $", "save%", "parity", "schema", "p95d%", "status"))
    for r in result["recipes"]:
        m = r["metrics"]
        lines.append("%-16s %9.2f %8.1f %8.2f %8s %8.1f  %s%s" % (
            r["id"], m["cpk_usd"], m["cpk_savings_pct"], m["quality_parity_pct"],
            "-" if m["schema_valid_pct"] is None else "%.2f" % m["schema_valid_pct"],
            m["p95_latency_delta_pct"], r["status"].upper(),
            (" [%s]" % r["winner_role"]) if r.get("winner_role") else
            ((" fails: " + ",".join(r.get("failed_gates", []))) if r["status"] == "fail" else "")))
    for ep, t in result["ttl_analysis"].items():
        for w in t["warnings"]:
            lines.append(w)
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(prog="tokenleak_lab.pareto_engine", description="4-Gate eval + Pareto winners.")
    p.add_argument("--traces", required=True, help="sanitized traces .jsonl")
    p.add_argument("--mode", choices=["simulate", "live"], default="simulate")
    p.add_argument("--monthly-requests", type=int, default=400000)
    p.add_argument("--limit", type=int, default=None, help="only the first N traces (live cost control)")
    p.add_argument("--out", default=None, help="write full JSON results here")
    args = p.parse_args(argv)
    traces = read_jsonl(args.traces)
    res = run(traces, args.mode, {"monthly_requests": args.monthly_requests}, args.limit)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=1)
    print(summarize(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
