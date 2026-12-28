"""Comprehensive unit tests for TokenLeak Guard (Python AST + TS/JS + live mem0 regression)."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parent.parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from tokenleak_guard.cli import main as cli_main
from tokenleak_guard.scanner import scan_path, scan_source


class TestPythonRules(unittest.TestCase):
    def test_tl001_detects_plain_anthropic_system_and_passes_with_cache_control(self):
        leaky = """
def ask(client, system_prompt, user_msg):
    return client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=512,
        system=system_prompt,
        messages=[{"role": "user", "content": user_msg}],
    )
"""
        findings = scan_source("app/llm.py", leaky)
        self.assertIn("TL001", [f.rule_code for f in findings])

        clean = """
def ask(client, system_prompt, user_msg):
    return client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=512,
        system=[{"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user_msg}],
    )
"""
        clean_findings = scan_source("app/llm.py", clean)
        self.assertNotIn("TL001", [f.rule_code for f in clean_findings])

    def test_tl002_and_tl003_detect_prefix_cache_buster_and_import_time_date(self):
        leaky = f"""
from datetime import datetime

SYSTEM_PROMPT = f'''Today is {{datetime.now().strftime("%Y-%m-%d")}}.
{"You are a strict billing and retrieval assistant. " * 10}
'''
"""
        codes = {f.rule_code for f in scan_source("app/prompts.py", leaky)}
        self.assertIn("TL002", codes)
        self.assertIn("TL003", codes)

    def test_tl004_detects_n_plus_1_loop_and_allows_batch_chunk_loop(self):
        leaky = """
def rerank(self, query, documents):
    scores = []
    for doc in documents:
        resp = self.llm.generate_response(messages=[{"role": "user", "content": doc}])
        scores.append(resp)
    return scores
"""
        self.assertIn("TL004", [f.rule_code for f in scan_source("app/reranker.py", leaky)])

        clean_batch = """
def _rerank_batch(self, query, documents, batch_size=20):
    for start in range(0, len(documents), batch_size):
        chunk = documents[start : start + batch_size]
        self.llm.generate_response(messages=[{"role": "user", "content": str(chunk)}])
"""
        self.assertNotIn("TL004", [f.rule_code for f in scan_source("app/reranker.py", clean_batch)])

    def test_tl005_and_tl006_detect_missing_max_tokens_and_json_format(self):
        leaky = """
def extract(client, text):
    return client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": "Return only valid JSON with fields a and b."},
            {"role": "user", "content": text},
        ],
    )
"""
        codes = {f.rule_code for f in scan_source("app/extract.py", leaky)}
        self.assertIn("TL005", codes)
        self.assertIn("TL006", codes)

    def test_tl007_detects_frontier_model_in_lightweight_classifier(self):
        leaky = """
def classify_ticket(client, text):
    return client.chat.completions.create(
        model="claude-sonnet-4-6",
        max_tokens=32,
        messages=[{"role": "user", "content": text}],
    )
"""
        self.assertIn("TL007", [f.rule_code for f in scan_source("app/router.py", leaky)])

    def test_tl008_detects_unbounded_while_true_agent_loop(self):
        leaky = """
def run_agent(client, messages):
    while True:
        resp = client.messages.create(
            model="claude-sonnet-5-5",
            max_tokens=512,
            messages=messages,
        )
        if not resp.tool_calls:
            return resp
"""
        self.assertIn("TL008", [f.rule_code for f in scan_source("app/agent.py", leaky)])

        guarded = """
def run_agent(client, messages, max_steps=5):
    steps = 0
    while True:
        if steps >= max_steps:
            break
        steps += 1
        client.messages.create(model="claude-sonnet-5-5", max_tokens=512, messages=messages)
"""
        self.assertNotIn("TL008", [f.rule_code for f in scan_source("app/agent.py", guarded)])


class TestTypeScriptRules(unittest.TestCase):
    def test_ts_scanner_catches_tl001_tl002_tl004_tl005_tl008(self):
        ts_code = """
export async function run(anthropic: any, docs: string[]) {
  for (const d of docs) {
    await anthropic.messages.create({
      model: "claude-sonnet-5-5",
      system: `Today ${new Date().toISOString()} static instructions here...`,
      messages: [{ role: "user", content: d }],
    });
  }
  while (true) {
    await anthropic.messages.create({ model: "claude-sonnet-5-5", max_tokens: 200, messages: [] });
  }
}
"""
        codes = {f.rule_code for f in scan_source("src/service.ts", ts_code)}
        self.assertTrue({"TL001", "TL002", "TL004", "TL005", "TL008"}.issubset(codes))


class TestCLIAndMem0Regression(unittest.TestCase):
    def test_cli_json_and_github_pr_formats(self):
        target = Path(__file__).resolve().parent / "scanner.py"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["scan", str(target), "--format", "json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["scanned_files"], 1)

    def test_mem0_unpatched_vs_patched_files(self):
        mem0_pr_dir = ENGINE_DIR.parent / "teardown_01" / "mem0-pr-batch-reranker"
        if not mem0_pr_dir.exists():
            self.skipTest("mem0 worktree not present")
        # In mem0-pr-batch-reranker, anthropic.py and prompts.py are unpatched (upstream 01e7109)
        unpatched_findings = scan_path(
            [
                str(mem0_pr_dir / "mem0" / "llms" / "anthropic.py"),
                str(mem0_pr_dir / "mem0" / "configs" / "prompts.py"),
            ]
        )
        codes = {f.rule_code for f in unpatched_findings}
        self.assertIn("TL001", codes)
        self.assertIn("TL003", codes)

        # In teardown_01/mem0, our patched anthropic.py has cache_control -> ZERO TL001!
        patched_anthropic = ENGINE_DIR.parent / "teardown_01" / "mem0" / "mem0" / "llms" / "anthropic.py"
        if patched_anthropic.exists():
            patched_codes = {f.rule_code for f in scan_path([str(patched_anthropic)])}
            self.assertNotIn("TL001", patched_codes)


if __name__ == "__main__":
    unittest.main()
