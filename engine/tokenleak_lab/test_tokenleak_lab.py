"""Test suite for tokenleak_lab (stdlib unittest only).

    python3 -m unittest discover -s apps/tokenleak-patroll/engine/tokenleak_lab -v
"""

import json
import os
import re
import sys
import tempfile
import unittest
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from tokenleak_lab import pareto_engine as pe  # noqa: E402
from tokenleak_lab import report_generator as rg  # noqa: E402
from tokenleak_lab import sanitizer as sz  # noqa: E402
from tokenleak_lab import ttl_simulator as ttl  # noqa: E402

SAMPLE = os.path.join(HERE, "sample_traces.jsonl")
_WEB_CANDIDATES = (
    os.path.normpath(os.path.join(HERE, "..", "..", "web", "pareto-report.html")),
    os.path.normpath(os.path.join(HERE, "..", "..", "pareto-report.html")),
)
WEB_REPORT = next((p for p in _WEB_CANDIDATES if os.path.isfile(p)), _WEB_CANDIDATES[0])

_SIM_CACHE = {}


def sample_result():
    if "r" not in _SIM_CACHE:
        _SIM_CACHE["traces"] = sz.read_jsonl(SAMPLE)
        _SIM_CACHE["r"] = pe.run_simulate(_SIM_CACHE["traces"])
    return _SIM_CACHE["r"]


def recipe(result, rid):
    return next(r for r in result["recipes"] if r["id"] == rid)


# =========================================================================== #
# Sanitizer
# =========================================================================== #

class TestSanitizer(unittest.TestCase):
    def setUp(self):
        self.s = sz.Sanitizer(redact_terms=["Acme Corp", "홍길동"])

    def test_korean_rrn(self):
        out = self.s.sanitize_text("주민번호 900101-1234567 확인 부탁")
        self.assertEqual(out, "주민번호 [RRN_1] 확인 부탁")
        self.assertNotIn("1234567", out)

    def test_rrn_requires_valid_gender_digit(self):
        self.assertIn("900101-5234567", sz.Sanitizer().sanitize_text("x 900101-5234567 y"))

    def test_korean_mobile_variants_are_consistent(self):
        out = self.s.sanitize_text("010-1234-5678 / 01012345678 / 011-123-4567")
        self.assertEqual(out, "[PHONE_1] / [PHONE_1] / [PHONE_2]")

    def test_global_phone(self):
        out = self.s.sanitize_text("Call +1 415-555-0100 or (415) 555-0199, office 02-123-4567")
        self.assertNotIn("555", out)
        self.assertNotIn("123-4567", out)
        self.assertEqual(out.count("[PHONE_"), 3)

    def test_email_consistent_pseudonyms(self):
        out = self.s.sanitize_text("a@x.com, B@x.com, a@x.com, Kim.Lee+ops@corp.co.kr")
        self.assertEqual(out, "[EMAIL_1], [EMAIL_2], [EMAIL_1], [EMAIL_3]")

    def test_case_insensitive_email_mapping(self):
        out = self.s.sanitize_text("Ops@Corp.com ops@corp.com")
        self.assertEqual(out, "[EMAIL_1] [EMAIL_1]")

    def test_api_keys(self):
        text = ("anthropic sk-ant-api03-AbCdEfGhIjKlMnOp_qrs openai sk-proj-ABCDEFGHIJKLMNOPQRSTuvwx "
                "github ghp_abcdefghijklmnopqrstuvwxyz0123456789 aws AKIAABCDEFGHIJKLMNOP")
        out = self.s.sanitize_text(text)
        self.assertNotIn("sk-ant", out)
        self.assertNotIn("sk-proj", out)
        self.assertNotIn("ghp_", out)
        self.assertNotIn("AKIA", out)
        self.assertEqual(len(set(re.findall(r"\[API_KEY_\d+\]", out))), 4)

    def test_bearer_token_keeps_scheme(self):
        out = self.s.sanitize_text("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc.def")
        self.assertEqual(out, "Authorization: Bearer [API_KEY_1]")

    def test_anthropic_key_not_half_matched(self):
        out = self.s.sanitize_text("key=sk-ant-api03-zzzzzzzzzzzzzzzzzzzz")
        self.assertEqual(out, "key=[API_KEY_1]")

    def test_credit_cards(self):
        out = self.s.sanitize_text("card 4242 4242 4242 4242 and 4111-1111-1111-1111 and 4012888888881881")
        self.assertEqual(out.count("[CARD_"), 3)
        self.assertNotIn("4242", out)

    def test_luhn_invalid_long_number_kept(self):
        self.assertFalse(sz.luhn_valid("1234567890123456"))
        out = sz.Sanitizer().sanitize_text("order 1234567890123456")
        self.assertIn("1234567890123456", out)

    def test_ipv4(self):
        out = self.s.sanitize_text("from 192.168.10.24 and 8.8.8.8 but not 999.1.1.1 or v1.2.3")
        self.assertIn("[IP_1]", out)
        self.assertIn("[IP_2]", out)
        self.assertIn("999.1.1.1", out)
        self.assertIn("v1.2.3", out)

    def test_custom_terms(self):
        out = self.s.sanitize_text("ACME CORP 고객 홍길동 님, acme corp 재계약")
        self.assertEqual(out, "[TERM_1] 고객 [TERM_2] 님, [TERM_1] 재계약")

    def test_placeholders_are_idempotent(self):
        once = self.s.sanitize_text("mail a@b.io phone 010-1111-2222")
        self.assertEqual(sz.Sanitizer().sanitize_text(once), once)

    def test_structure_preserved_and_skip_keys(self):
        rec = {"trace_id": "tr_1", "timestamp": "2026-12-14T09:00:00+09:00", "endpoint": "support_agent",
               "static_prefix_tokens": 5200, "input": "a@b.io", "nested": {"msgs": ["010-1234-5678", 3]}}
        out = self.s.sanitize_obj(rec)
        self.assertEqual(list(out.keys()), list(rec.keys()))
        self.assertEqual(out["timestamp"], rec["timestamp"])
        self.assertEqual(out["static_prefix_tokens"], 5200)
        self.assertEqual(out["input"], "[EMAIL_1]")
        self.assertEqual(out["nested"]["msgs"], ["[PHONE_1]", 3])

    def test_summary_counts(self):
        self.s.sanitize_text("a@b.io a@b.io c@d.io")
        summ = self.s.summary()
        self.assertEqual(summ["redactions_by_category"]["EMAIL"], 3)
        self.assertEqual(summ["unique_entities_by_category"]["EMAIL"], 2)

    def test_sample_traces_are_already_clean(self):
        rows = sz.read_jsonl(SAMPLE)
        clean, _hist, summ = sz.sanitize_records(rows)
        self.assertEqual(summ["redactions_by_category"], {})
        self.assertEqual(json.dumps(clean, ensure_ascii=False), json.dumps(rows, ensure_ascii=False))


class TestHistogram(unittest.TestCase):
    def test_parse_timestamp_forms(self):
        self.assertEqual(sz.parse_timestamp(1700000000), 1700000000.0)
        self.assertEqual(sz.parse_timestamp(1700000000000), 1700000000.0)
        self.assertEqual(sz.parse_timestamp("2026-01-01T00:00:00Z"), sz.parse_timestamp("2026-01-01T09:00:00+09:00"))

    def test_percentile_linear(self):
        self.assertEqual(sz.percentile([1, 2, 3, 4], 50), 2.5)
        self.assertEqual(sz.percentile([10], 90), 10.0)
        self.assertIsNone(sz.percentile([], 50))

    def test_traffic_histogram(self):
        recs = [{"endpoint": "a", "ts": t} for t in (0, 60, 120, 600, 4800)] + [{"endpoint": "b", "ts": 5}]
        h = sz.traffic_histogram(recs)
        self.assertEqual(h["a"]["request_count"], 5)
        ia = h["a"]["inter_arrival_seconds"]
        self.assertEqual(ia["count"], 4)
        self.assertEqual(ia["pct_gaps_le_5m"], 50.0)    # 60, 60 of [60, 60, 480, 4200]
        self.assertEqual(ia["pct_gaps_le_60m"], 75.0)
        self.assertEqual(ia["p50"], 270.0)
        self.assertEqual(h["a"]["timestamps"], [0.0, 60.0, 120.0, 600.0, 4800.0])
        self.assertIsNone(h["b"]["inter_arrival_seconds"]["p50"])

    def test_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst, hist = (os.path.join(d, n) for n in ("in.jsonl", "out.jsonl", "h.json"))
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"endpoint": "e", "timestamp": 100, "input": "홍길동 900101-2345678 a@b.io"},
                                    ensure_ascii=False) + "\n\n")
                fh.write(json.dumps({"endpoint": "e", "timestamp": 400, "input": "a@b.io"}) + "\n")
            stderr = sys.stderr
            sys.stderr = open(os.devnull, "w")
            try:
                rc = sz.main(["--in", src, "--out", dst, "--histogram", hist, "--redact-terms", "홍길동"])
            finally:
                sys.stderr.close()
                sys.stderr = stderr
            self.assertEqual(rc, 0)
            rows = sz.read_jsonl(dst)
            self.assertEqual(rows[0]["input"], "[TERM_1] [RRN_1] [EMAIL_1]")
            self.assertEqual(rows[1]["input"], "[EMAIL_1]")
            with open(hist, encoding="utf-8") as fh:
                h = json.load(fh)
            self.assertEqual(h["e"]["inter_arrival_seconds"]["p50"], 300.0)


# =========================================================================== #
# TTL simulator
# =========================================================================== #

class TestTTLSimulator(unittest.TestCase):
    def test_dense_traffic_positive_roi(self):
        ts = [i * 60.0 for i in range(100)]          # every minute
        rep = ttl.simulate(ts, 5000, 500, monthly_requests=100000)
        p5 = rep["policies"]["ephemeral_5m"]
        self.assertEqual(p5["cache_writes"], 1)
        self.assertEqual(p5["cache_hits"], 99)
        self.assertLess(p5["delta_vs_no_cache_pct"], -70)
        self.assertEqual(rep["warnings"], [])
        self.assertIn(rep["recommended_policy"], ("ephemeral_5m", "ephemeral_1h"))

    def test_exact_cost_arithmetic(self):
        rep = ttl.replay([0, 10, 20], 2000, 100, "ephemeral_5m", input_price_per_mtok=1.0)
        expected = (2000 * 1.25 + 100 + 2 * (2000 * 0.10 + 100)) / 1e6
        self.assertAlmostEqual(rep["cost_usd"], expected, places=12)
        self.assertEqual(rep["events"], ["write", "hit", "hit"])

    def test_sparse_traffic_negative_roi_warning(self):
        ts = [i * 720.0 for i in range(30)]          # one request every 12 minutes
        rep = ttl.simulate(ts, 8000, 0, endpoint="nightly")
        p5 = rep["policies"]["ephemeral_5m"]
        self.assertTrue(p5["negative_roi"])
        self.assertEqual(p5["cache_hits"], 0)
        self.assertAlmostEqual(p5["delta_vs_no_cache_pct"], 25.0, places=6)
        self.assertTrue(any(w.startswith("NEGATIVE ROI WARNING") and "ephemeral_5m" in w for w in rep["warnings"]))
        self.assertNotEqual(rep["recommended_policy"], "ephemeral_5m")
        self.assertEqual(rep["recommended_policy"], "ephemeral_1h")   # 12-min gaps fit inside 1h

    def test_very_sparse_blocks_both_caches(self):
        ts = [i * 7200.0 for i in range(10)]         # every 2 hours
        rep = ttl.simulate(ts, 8000, 200)
        self.assertTrue(rep["policies"]["ephemeral_5m"]["negative_roi"])
        self.assertTrue(rep["policies"]["ephemeral_1h"]["negative_roi"])
        self.assertEqual(rep["recommended_policy"], "no_cache")
        self.assertEqual(len(rep["warnings"]), 2)
        self.assertEqual(rep["recommended_savings_pct"], 0.0)

    def test_sliding_vs_fixed_window(self):
        ts = [0, 200, 400, 600]                      # each gap < 300s, span > 300s
        sliding = ttl.replay(ts, 2000, 0, "ephemeral_5m", window="sliding")
        fixed = ttl.replay(ts, 2000, 0, "ephemeral_5m", window="fixed")
        self.assertEqual(sliding["events"], ["write", "hit", "hit", "hit"])
        self.assertEqual(fixed["events"], ["write", "hit", "write", "hit"])
        self.assertLess(sliding["cost_usd"], fixed["cost_usd"])

    def test_expiry_boundary_is_exclusive(self):
        rep = ttl.replay([0, 300], 2000, 0, "ephemeral_5m")
        self.assertEqual(rep["events"], ["write", "write"])

    def test_concurrent_requests_both_write(self):
        rep = ttl.replay([5, 5, 6], 2000, 0, "ephemeral_5m")
        self.assertEqual(rep["events"], ["write", "write", "hit"])

    def test_below_min_cacheable_never_caches(self):
        rep = ttl.simulate([0, 10, 20], 500, 100)
        for pol in ("ephemeral_5m", "ephemeral_1h"):
            self.assertEqual(rep["policies"][pol]["delta_vs_no_cache_pct"], 0.0)
            self.assertFalse(rep["policies"][pol]["negative_roi"])

    def test_openai_never_negative(self):
        ts = [i * 3600.0 for i in range(5)]
        rep = ttl.simulate(ts, 4000, 100, provider="openai")
        self.assertEqual(rep["warnings"], [])

    def test_dynamic_list_and_unsorted_input(self):
        rep = ttl.simulate([20, 0, 10], 2000, [3, 1, 2], input_price_per_mtok=1.0)
        exp = (2000 * 1.25 + 1 + 2000 * 0.1 + 2 + 2000 * 0.1 + 3) / 1e6
        self.assertAlmostEqual(rep["policies"]["ephemeral_5m"]["cost_usd"], exp, places=12)
        with self.assertRaises(ValueError):
            ttl.replay([10, 0], 2000, 0, "ephemeral_5m")
        with self.assertRaises(ValueError):
            ttl.replay([0, 1], 2000, [1], "ephemeral_5m")

    def test_monthly_projection(self):
        rep = ttl.simulate([0, 60], 2000, 0, monthly_requests=1000)
        nc = rep["policies"]["no_cache"]
        self.assertAlmostEqual(nc["monthly_cost_usd"], nc["cost_usd"] / 2 * 1000)


# =========================================================================== #
# Gates, Pareto, schema validator
# =========================================================================== #

class TestGatesAndPareto(unittest.TestCase):
    def metrics(self, **kw):
        m = {"schema_valid_pct": 100.0, "quality_parity_pct": 99.0, "p95_latency_delta_pct": 0.0,
             "cpk_savings_pct": 40.0}
        m.update(kw)
        return m

    def test_all_pass(self):
        self.assertTrue(all(g["passed"] for g in pe.evaluate_gates(self.metrics()).values()))

    def test_threshold_boundaries_inclusive(self):
        g = pe.evaluate_gates(self.metrics(schema_valid_pct=99.5, quality_parity_pct=98.0,
                                           p95_latency_delta_pct=10.0, cpk_savings_pct=15.0))
        self.assertTrue(all(x["passed"] for x in g.values()))

    def test_each_gate_fails_independently(self):
        cases = {"schema_gate": dict(schema_valid_pct=99.4), "quality_gate": dict(quality_parity_pct=97.9),
                 "latency_gate": dict(p95_latency_delta_pct=10.1), "cpk_gate": dict(cpk_savings_pct=14.9)}
        for gate, kw in cases.items():
            g = pe.evaluate_gates(self.metrics(**kw))
            self.assertEqual([k for k, v in g.items() if not v["passed"]], [gate])

    def test_not_applicable_schema_passes(self):
        self.assertTrue(pe.evaluate_gates(self.metrics(schema_valid_pct=None))["schema_gate"]["passed"])

    def test_pareto_frontier(self):
        pts = [{"id": "a", "cpk": 10, "parity": 99.9}, {"id": "b", "cpk": 7, "parity": 99.0},
               {"id": "c", "cpk": 8, "parity": 98.5},   # dominated by b
               {"id": "d", "cpk": 4, "parity": 98.2}, {"id": "e", "cpk": 10, "parity": 99.5}]  # e dominated by a
        self.assertEqual(pe.pareto_frontier(pts), ["d", "b", "a"])

    def test_select_winners_ignores_failing(self):
        def r(i, cpk, par, ok=True):
            return {"id": i, "all_gates_passed": ok, "metrics": {"cpk_usd": cpk, "quality_parity_pct": par}}
        res = [r("baseline", 20, 100), r("cons", 12, 100), r("bal", 8, 99.3), r("agg", 5, 98.4),
               r("naive", 1, 91.2, ok=False)]
        winners, front = pe.select_winners(res)
        self.assertEqual(dict(winners), {"conservative": "cons", "balanced": "bal", "aggressive": "agg"})
        self.assertNotIn("naive", front)
        self.assertNotIn("baseline", front)

    def test_schema_validator(self):
        sch = pe.ENDPOINT_SCHEMAS["support_agent"]
        self.assertEqual(pe.validate_schema({"answer": "x", "intent": "billing", "escalate": False}, sch), [])
        self.assertTrue(pe.validate_schema({"answer": "x", "intent": "nope", "escalate": False}, sch))
        self.assertTrue(pe.validate_schema({"answer": "x", "intent": "billing"}, sch))
        self.assertTrue(pe.validate_schema({"answer": "", "intent": "billing", "escalate": 0}, sch))
        self.assertTrue(pe.validate_schema(3, {"type": "boolean"}))
        self.assertTrue(pe.validate_schema(True, {"type": "integer"}))
        self.assertTrue(pe.validate_schema({"a": 1}, {"type": "object", "additionalProperties": False}))
        ok, _ = pe.check_output_schema('```json\n{"answer":"a","citations":["d"]}\n```', pe.ENDPOINT_SCHEMAS["rag_search"])
        self.assertTrue(ok)
        ok, errs = pe.check_output_schema("Sure! Here's the answer", sch)
        self.assertFalse(ok)
        self.assertEqual(errs, ["not valid JSON"])

    def test_phatic_filter(self):
        for s in ("감사합니다!", "thanks!", "ok", "넵", "Thank you so much"):
            self.assertTrue(pe.is_phatic(s), s)
        for s in ("How do I export invoices?", "okta SSO 설정 방법 알려주세요 자세하게 부탁드립니다", ""):
            self.assertFalse(pe.is_phatic(s), s)


# =========================================================================== #
# Simulate-mode engine on the sample workload
# =========================================================================== #

class TestSimulateEngine(unittest.TestCase):
    def test_sample_shape(self):
        r = sample_result()
        self.assertEqual(r["workload"]["traces"], 200)
        self.assertEqual(len(r["recipes"]), 8)
        self.assertEqual(r["label"], "simulated")
        self.assertEqual(sum(1 for t in _SIM_CACHE["traces"] if t.get("showcase")), 12)

    def test_tiers_cover_1_to_4(self):
        self.assertEqual(sorted({x["tier"] for x in sample_result()["recipes"]}), [0, 1, 2, 3, 4])

    def test_deterministic(self):
        a = pe.run_simulate(_SIM_CACHE.get("traces") or sz.read_jsonl(SAMPLE))
        b = sample_result()
        for ra, rb in zip(a["recipes"], b["recipes"]):
            self.assertEqual(json.dumps(ra["metrics"]), json.dumps(rb["metrics"]))

    def test_naive_swap_rejected_by_quality_gate(self):
        naive = recipe(sample_result(), "t4_naive_swap")
        self.assertEqual(naive["status"], "fail")
        self.assertIn("quality_gate", naive["failed_gates"])
        self.assertLess(naive["metrics"]["quality_parity_pct"], 98.0)
        self.assertAlmostEqual(naive["metrics"]["quality_parity_pct"], 91.25, places=2)
        # It is the cheapest option, which is exactly why the gate matters.
        self.assertEqual(min(sample_result()["recipes"], key=lambda x: x["metrics"]["cpk_usd"])["id"], "t4_naive_swap")

    def test_only_naive_fails(self):
        failing = [x["id"] for x in sample_result()["recipes"] if x["status"] == "fail"]
        self.assertEqual(failing, ["t4_naive_swap"])

    def test_green_zone_winners(self):
        r = sample_result()
        self.assertEqual(dict(r["winners"]), {"conservative": "t1_cache", "balanced": "t3_router",
                                              "aggressive": "t3_cascade"})
        self.assertEqual(r["recommended"], "t3_router")
        for rid in r["winners"].values():
            rec = recipe(r, rid)
            self.assertTrue(rec["all_gates_passed"])
            self.assertGreaterEqual(rec["metrics"]["cpk_savings_pct"], 15.0)
            self.assertGreaterEqual(rec["metrics"]["quality_parity_pct"], 98.0)

    def test_baseline_reference(self):
        b = recipe(sample_result(), "baseline")
        self.assertEqual(b["status"], "reference")
        self.assertEqual(b["metrics"]["cpk_savings_pct"], 0.0)
        self.assertEqual(dict(b["metrics"]["route_mix"]), {"frontier": 200})

    def test_true_cpk_includes_overheads(self):
        r = sample_result()
        router = recipe(r, "t3_router")["metrics"]["cost_breakdown_per_1k"]
        self.assertGreater(router["router"], 0)
        self.assertGreater(router["retry"], 0)
        self.assertGreater(router["cache_write"], 0)
        total = sum(router.values())
        self.assertAlmostEqual(total, recipe(r, "t3_router")["metrics"]["cpk_usd"], places=9)

    def test_ttl_profiles_match_report_claims(self):
        t = sample_result()["ttl_analysis"]
        self.assertEqual(t["support_agent"]["policies"]["ephemeral_5m"]["delta_vs_no_cache_pct"], -68.4)
        night = t["nightly_report"]["policies"]["ephemeral_5m"]
        self.assertEqual(night["delta_vs_no_cache_pct"], 22.8)
        self.assertTrue(night["negative_roi"])
        self.assertNotEqual(t["nightly_report"]["recommended_policy"], "ephemeral_5m")

    def test_cache_recipe_never_uses_blocked_policy(self):
        r = sample_result()
        for ep, a in r["ttl_analysis"].items():
            self.assertFalse(a["policies"][a["recommended_policy"]]["negative_roi"], ep)

    def test_showcase_routes(self):
        per = {p["trace_id"]: p for p in recipe(sample_result(), "t3_router")["per_trace"]}
        routes = [per[t["trace_id"]]["route"] for t in _SIM_CACHE["traces"] if t.get("showcase")]
        self.assertGreaterEqual(routes.count("budget"), 3)
        self.assertGreaterEqual(routes.count("escalated"), 2)
        self.assertGreaterEqual(routes.count("frontier"), 3)
        self.assertIn("filtered", routes)

    def test_phatic_filter_saves_llm_call(self):
        per = recipe(sample_result(), "t1_filter")["per_trace"]
        templ = [p for p in per if p["served_by"] == "template"]
        self.assertTrue(templ)
        self.assertTrue(all(p["cost_usd"] == 0 for p in templ))


# =========================================================================== #
# Live mode with a fake HTTP transport (no network)
# =========================================================================== #

class FakeTransport:
    def __init__(self, judge_winner="tie", fail_first=0):
        self.calls = []
        self.judge_winner = judge_winner
        self.fail_first = fail_first

    def __call__(self, url, headers, payload, timeout=120):
        self.calls.append((url, headers, payload))
        if self.fail_first:
            self.fail_first -= 1
            raise pe.HTTPError(429, "rate limited")
        prompt = payload["messages"][-1]["content"]
        is_judge = "strict QA judge" in prompt
        is_router = "Classify difficulty" in json.dumps(payload.get("system", ""))
        if is_judge:
            text = json.dumps({"winner": self.judge_winner, "rationale": "ok"})
        elif is_router:
            text = "SIMPLE"
        else:
            text = json.dumps({"answer": "candidate answer", "intent": "how_to", "escalate": False})
        if "anthropic" in url:
            return {"content": [{"type": "text", "text": text}],
                    "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 50,
                              "cache_creation_input_tokens": 0}}
        return {"choices": [{"message": {"content": text}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 20}}}


class TestLiveRunner(unittest.TestCase):
    ENV = {"ANTHROPIC_API_KEY": "test-a", "OPENAI_API_KEY": "test-o"}

    def runner(self, **kw):
        return pe.LiveRunner(post=FakeTransport(**kw), env=self.ENV, sleep=lambda s: None)

    def test_anthropic_call_cost_and_cache_control(self):
        lr = self.runner()
        r = lr.call("claude-sonnet-4-5", "sys", "hi", cache=True)
        url, headers, payload = lr.post.calls[0]
        self.assertIn("api.anthropic.com/v1/messages", url)
        self.assertEqual(headers["x-api-key"], "test-a")
        self.assertEqual(payload["system"][0]["cache_control"], {"type": "ephemeral"})
        exp = (100 * 3.0 + 50 * 0.1 * 3.0 + 20 * 15.0) / 1e6
        self.assertAlmostEqual(r["cost_usd"], exp, places=12)

    def test_openai_call_separates_cached_tokens(self):
        r = self.runner().call("gpt-5-mini", "sys", "hi")
        self.assertEqual(r["usage"], {"input": 100, "output": 10, "cache_write": 0, "cache_read": 20})

    def test_retry_on_429(self):
        lr = self.runner(fail_first=2)
        r = lr.call("gpt-5-mini", "", "hi")
        self.assertEqual(r["retries"], 2)
        self.assertEqual(len(lr.post.calls), 3)

    def test_missing_key(self):
        lr = pe.LiveRunner(post=FakeTransport(), env={})
        with self.assertRaises(RuntimeError):
            lr.call("claude-sonnet-4-5", "", "hi")

    def test_judge_position_swap_mapping(self):
        # Judge always says "A": candidate is A only in the swapped position -> win, loss per judge.
        v, _notes, _c = self.runner(judge_winner="A").judge("q", "baseline", "candidate")
        self.assertEqual(v, ["loss", "win", "loss", "win"])
        v, _n, _c = self.runner(judge_winner="tie").judge("q", "baseline", "candidate")
        self.assertEqual(v, ["tie"] * 4)

    def test_identical_outputs_skip_judging(self):
        lr = self.runner()
        v, _n, cost = lr.judge("q", "same", " same ")
        self.assertEqual(v, ["tie"] * 4)
        self.assertEqual(cost, 0.0)
        self.assertEqual(lr.post.calls, [])

    def test_live_run_end_to_end(self):
        traces = [t for t in sz.read_jsonl(SAMPLE) if t["endpoint"] == "support_agent"][:3]
        res = pe.run(traces, mode="live", runner=self.runner(), workload={"monthly_requests": 1000})
        self.assertEqual(res["label"], "live")
        self.assertEqual(len(res["recipes"]), 8)
        for r in res["recipes"]:
            self.assertIn(r["status"], ("reference", "pass", "fail"))
            self.assertEqual(set(r["gates"]), set(pe.GATES))


# =========================================================================== #
# HTML report
# =========================================================================== #

class _Collector(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self)
        self.stack, self.footer, self.links, self.scripts_src, self.stylesheets = [], [], [], [], []
        self.in_footer = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "footer":
            self.in_footer += 1
        if tag == "a" and "href" in a:
            self.links.append(a["href"])
        if tag == "script" and a.get("src"):
            self.scripts_src.append(a["src"])
        if tag == "link" and a.get("rel") == "stylesheet":
            self.stylesheets.append(a.get("href"))

    def handle_endtag(self, tag):
        if tag == "footer":
            self.in_footer -= 1

    def handle_data(self, data):
        if self.in_footer and data.strip():
            self.footer.append(data.strip())


class TestReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = os.path.join(cls.tmp.name, "pareto-report.html")
        _path, cls.result, cls.payload = rg.generate(SAMPLE, cls.out)
        with open(cls.out, encoding="utf-8") as fh:
            cls.html = fh.read()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def embedded(self, html=None):
        m = re.search(r'<script type="application/json" id="report-data">(.*?)</script>', html or self.html, re.S)
        self.assertIsNotNone(m)
        return json.loads(m.group(1))

    def test_zero_external_resources(self):
        p = _Collector()
        p.feed(self.html)
        self.assertEqual(p.scripts_src, [])
        self.assertEqual(p.stylesheets, [])
        self.assertIsNone(re.search(r"""(src|href)\s*=\s*["'](https?:)?//""", self.html))
        self.assertNotIn("@import", self.html)
        self.assertIsNone(re.search(r"url\(\s*['\"]?https?:", self.html))
        self.assertIn("default-src 'none'", self.html)

    def test_footer_only_company_and_email(self):
        p = _Collector()
        p.feed(self.html)
        self.assertEqual(" ".join(p.footer), "와이엘디에이치 (488-13-02187) · developer.ohead@gmail.com")
        self.assertEqual(self.html.count("<footer"), 1)

    def test_back_link_and_language_toggle(self):
        self.assertIn('href="./index.html"', self.html)
        self.assertIn('data-lang="ko"', self.html)
        self.assertIn('data-lang="en"', self.html)
        for key in ("Sample Audited Workload Demo (B2B SaaS Support & RAG Agent · 200 Sanitized Traces)",
                    "샘플 감사 워크로드 데모", "NEGATIVE ROI WARNING", "Failed Naive Swap", "Naive Swap 실패"):
            self.assertIn(key, self.html)

    def test_both_languages_have_same_keys(self):
        block = re.search(r"var T=\{\nko:\{(.*?)\},\nen:\{(.*?)\}\n\};", self.html, re.S)
        self.assertIsNotNone(block)
        keys = [set(re.findall(r'(?:^|,)([a-z_0-9]+):', b)) for b in block.groups()]
        self.assertEqual(keys[0], keys[1])

    def test_payload_contents(self):
        d = self.embedded()
        self.assertEqual(len(d["recipes"]), 8)
        self.assertEqual(len(d["traces"]), 12)
        self.assertEqual(d["recommended"], "t3_router")
        self.assertEqual([t["ep"] for t in d["ttl"]], ["support_agent", "nightly_report"])
        tags = set(tg for t in d["traces"] for tg in t["tags"])
        self.assertEqual(tags, {"changed", "small", "escalated", "naive_failed"})
        for t in d["traces"]:
            for side in ("baseline", "winner", "naive"):
                self.assertIn("output", t[side])
            self.assertTrue(t["title"]["ko"] and t["title"]["en"])
            self.assertTrue(t["rationale"]["ko"] and t["rationale"]["en"])
        naive = next(r for r in d["recipes"] if r["id"] == "t4_naive_swap")
        self.assertEqual(naive["m"]["parity"], 91.2)
        self.assertEqual(naive["status"], "fail")

    def test_no_raw_pii_in_report(self):
        for pat in (sz.EMAIL_RE, sz.RRN_RE, sz.KR_MOBILE_RE, sz.API_KEY_RE):
            hits = [m for m in pat.findall(self.html) if m != "developer.ohead@gmail.com"]
            self.assertEqual(hits, [], pat.pattern)

    def test_responsive_rules_present(self):
        self.assertIn('name="viewport" content="width=device-width,initial-scale=1"', self.html)
        self.assertIn("@media (max-width:640px)", self.html)
        self.assertIn("overflow-x:hidden", self.html)

    def test_script_breakout_escaped(self):
        payload = json.loads(json.dumps(self.payload))
        payload["traces"][0]["input"] = "</script><script>alert(1)</script>"
        html = rg.render_html(payload)
        self.assertEqual(self.embedded(html)["traces"][0]["input"], "</script><script>alert(1)</script>")
        self.assertEqual(html.count("<script>alert(1)"), 0)

    def test_generated_web_report_is_current(self):
        self.assertTrue(os.path.isfile(WEB_REPORT), "run report_generator.py to build web/pareto-report.html")
        with open(WEB_REPORT, encoding="utf-8") as fh:
            live = fh.read()
        a, b = self.embedded(live), self.embedded()
        a["meta"].pop("generated_at")
        b["meta"].pop("generated_at")
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
