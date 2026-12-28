# TokenLeak PATROLL — Eval-Backed LLM API Cost Optimization & CI Guard

- **Live Service & Free Local CSV Scanner:** https://tokenleak-patroll.github.io/
- **Interactive CTO Pareto Report Demo (200-Trace Diff Inspector):** https://tokenleak-patroll.github.io/pareto-report.html
- **Live Upstream Open-Source Contribution (`mem0ai/mem0`):** [Issue #8484](https://github.com/mem0ai/mem0/issues/8484) · [Draft PR #8485](https://github.com/mem0ai/mem0/pull/8485) (`LLMReranker` opt-in `batch_scoring`, 49/49 pytest passing)

## What's Inside

1. **Web Service & Browser-Local CSV Scanner (`index.html`, `engine.js`, `app.js`, `styles.css`)**
   - 100% client-side OpenAI & Anthropic billing/usage CSV parser (strict CSP `connect-src 'self'`, Web Worker parsing up to 20 MB), 30-second estimator, `mem0ai/mem0@01e7109` audited preset, interactive Pareto preview, CI Guard preview, transparent pricing, CTO FAQ, and zero-repo-access pilot intake.
   - Verified by **32/32 Node tests** (`node test_engine.mjs`).

2. **`tokenleak-guard` — Static AST Leak Scanner & GitHub Action (`engine/tokenleak_guard/`)**
   - Zero-dependency Python 3.9+ AST & TypeScript/JS scanner detecting 8 recurring LLM cost leaks (`TL001`–`TL008`): uncached Anthropic `system` prompts, cache-busting dynamic prefixes, import-time frozen dates, N+1 LLM loops, missing `max_tokens`, missing JSON `response_format`, frontier models in lightweight helpers, and unbounded `while True` agent loops.
   - Verified by **9/9 unit tests** including live regression checks against `mem0ai/mem0`.
   - **Drop-in GitHub Action:**
     ```yaml
     - uses: actions/checkout@v4
     - uses: tokenleak-patroll/tokenleak-patroll.github.io/engine/tokenleak_guard@main
       with:
         paths: "src"
         fail-on: "high"
         lang: "en"
     ```
   - **Run locally:**
     ```bash
     PYTHONPATH=engine python3 -m tokenleak_guard scan ./src --format github-pr
     ```

3. **`tokenleak-lab` — Zero-Trust Local PII Sanitizer, Cache TTL Simulator & 4-Gate Pareto Engine (`engine/tokenleak_lab/`)**
   - `sanitizer.py`: Local deterministic PII pseudonymizer (KR RRN, KR/global phones, emails, API keys, credit cards, IPv4, custom terms) + endpoint inter-arrival traffic histogram extractor.
   - `ttl_simulator.py`: Sequential event-replay simulator for Anthropic 5m (+25% write) vs 1h (+100% write) vs OpenAI caching — automatically raises **NEGATIVE ROI WARNING** when sparse traffic makes caching more expensive than no-cache.
   - `pareto_engine.py` & `report_generator.py`: 4-Gate Eval Harness (`Schema ≥99.5%`, `Dual-Judge Quality ≥98%`, `p95 Latency ≤+10%`, `True CPK Savings ≥15%`) supporting deterministic `simulate` and `live` HTTP modes, generating the self-contained interactive `pareto-report.html`.
   - Verified by **68/68 unit tests**.

4. **Case Study #01 (`case-study/`)**
   - Audited teardown report (`MEM0_TOKENLEAK_AUDIT_REPORT.md`) and backward-compatible git patch (`mem0_token_optimization.patch`) for `mem0ai/mem0@01e7109`.

## Run All 109 Tests

```bash
node test_engine.mjs
python3 -m unittest discover -s engine/tokenleak_guard -v
python3 -m unittest discover -s engine/tokenleak_lab -v
```

## Contact

Operated by **와이엘디에이치 (488-13-02187)** · `developer.ohead@gmail.com`
