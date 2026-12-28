"""AST-based Python and structural TypeScript/JavaScript LLM token-leak scanner."""

import ast
import os
import re
from pathlib import Path
from typing import Iterable, List, Optional, Set, Tuple

from .rules import RULES, SEVERITY_RANK, Finding, scale_monthly_waste

DEFAULT_IGNORE_DIRS: Set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".next",
    ".nuxt",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "site-packages",
}

TEST_DIR_NAMES: Set[str] = {"tests", "test", "__tests__", "spec"}

LLM_CALL_ENDINGS: Tuple[str, ...] = (
    ".messages.create",
    ".completions.create",
    ".responses.create",
    ".generate_response",
    ".generate_content",
    ".chat.create",
    "litellm.completion",
    "litellm.acompletion",
)

ANTHROPIC_CALL_ENDINGS: Tuple[str, ...] = (
    ".messages.create",
    ".messages.stream",
)

DYNAMIC_CALL_TOKENS: Tuple[str, ...] = (
    "datetime.now",
    "datetime.utcnow",
    "date.today",
    "time.time",
    "uuid4",
    "uuid1",
    "random.",
    "user_id",
    "session_id",
    "request_id",
    "current_time",
    "timestamp",
)

LIGHTWEIGHT_FUNC_HINTS: Tuple[str, ...] = (
    "classify",
    "rerank",
    "route",
    "triage",
    "tag",
    "categorize",
    "extract_intent",
    "detect_intent",
    "is_trivial",
    "filter",
    "score",
)

FRONTIER_MODEL_RE = re.compile(
    r"(claude-(?:opus|sonnet|fable|mythos)|gpt-4o(?!-mini)|gpt-4\.1(?!-mini|-nano)|gpt-5(?!-mini|-nano)|gpt-6(?:\.\d)?-(?:astra|sol))",
    re.IGNORECASE,
)

JSON_INSTRUCTION_RE = re.compile(
    r"\b(?:return|output|respond(?:\s+with)?)\s+(?:only\s+)?(?:valid\s+)?json\b",
    re.IGNORECASE,
)


def _dotted_name(node: ast.AST) -> str:
    parts: List[str] = []
    cur: Optional[ast.AST] = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    parts.reverse()
    return ".".join(parts)


def _snippet(lines: List[str], lineno: int) -> str:
    if 1 <= lineno <= len(lines):
        return lines[lineno - 1].strip()[:140]
    return ""


def _is_llm_call(node: ast.Call) -> Tuple[bool, str]:
    dotted = _dotted_name(node.func)
    for ending in LLM_CALL_ENDINGS:
        if dotted == ending.lstrip(".") or dotted.endswith(ending):
            return True, dotted
    return False, dotted


def _source_segment_safe(source: str, node: ast.AST) -> str:
    seg = ast.get_source_segment(source, node)
    return seg or ""


def _has_cache_control_in_node(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and child.value == "cache_control":
            return True
    return False


def _is_dynamic_expr(node: ast.AST, source: str) -> Optional[str]:
    seg = _source_segment_safe(source, node).lower()
    for tok in DYNAMIC_CALL_TOKENS:
        if tok in seg:
            return tok
    return None


def _is_prompt_var_name(name: str) -> bool:
    upper = name.upper()
    return any(k in upper for k in ("PROMPT", "SYSTEM", "INSTRUCTION"))


def _check_joined_str_prefix(node: ast.JoinedStr, source: str) -> Optional[str]:
    """Return dynamic token name if a dynamic FormattedValue occurs before substantial static text."""
    seen_static_chars = 0
    total_static_chars = sum(
        len(v.value) for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
    )
    if total_static_chars < 120:
        return None
    for part in node.values:
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            seen_static_chars += len(part.value)
        elif isinstance(part, ast.FormattedValue):
            dyn = _is_dynamic_expr(part.value, source)
            if dyn and seen_static_chars < max(160, int(total_static_chars * 0.25)):
                return dyn
    return None


class _PythonLeakVisitor(ast.NodeVisitor):
    def __init__(self, filepath: str, source: str, monthly_calls: int):
        self.filepath = filepath
        self.source = source
        self.lines = source.splitlines()
        self.monthly_calls = monthly_calls
        self.findings: List[Finding] = []
        self._func_stack: List[ast.AST] = []
        self._loop_stack: List[ast.AST] = []
        self._seen: Set[Tuple[str, int]] = set()
        self._file_has_cache_control = "cache_control" in source
        self._file_uses_anthropic = "messages.create" in source or "anthropic" in filepath.lower()

    def _add(self, code: str, lineno: int, symbol: str, detail_en: str, detail_ko: str) -> None:
        key = (code, lineno)
        if key in self._seen:
            return
        self._seen.add(key)
        rule = RULES[code]
        self.findings.append(
            Finding(
                rule_code=code,
                severity=rule.severity,
                file=self.filepath,
                line=lineno,
                symbol=symbol,
                snippet=_snippet(self.lines, lineno),
                detail_en=detail_en,
                detail_ko=detail_ko,
                est_monthly_usd=scale_monthly_waste(code, self.monthly_calls),
            )
        )

    def _current_symbol(self) -> str:
        if not self._func_stack:
            return "<module>"
        return getattr(self._func_stack[-1], "name", "<module>")

    def _func_has_cache_control(self) -> bool:
        if not self._func_stack:
            return self._file_has_cache_control
        return _has_cache_control_in_node(self._func_stack[-1])

    def _check_module_level_prompt(self, target_name: str, value: ast.AST, lineno: int) -> None:
        if not _is_prompt_var_name(target_name):
            return
        # TL003: import-time frozen datetime.now() / date.today()
        for child in ast.walk(value):
            if isinstance(child, ast.Call):
                dotted = _dotted_name(child.func)
                if any(t in dotted for t in ("datetime.now", "datetime.utcnow", "date.today")):
                    self._add(
                        "TL003",
                        lineno,
                        target_name,
                        f"Prompt constant `{target_name}` calls `{dotted}()` at import time; date will freeze across midnight.",
                        f"프롬프트 상수 `{target_name}`이 import 시점에 `{dotted}()`를 평가해 자정이 지나도 날짜가 고정됩니다.",
                    )
                    break
        # TL002: cache-busting dynamic expression at prefix of long f-string prompt
        if isinstance(value, ast.JoinedStr):
            dyn = _check_joined_str_prefix(value, self.source)
            if dyn:
                self._add(
                    "TL002",
                    lineno,
                    target_name,
                    f"Dynamic expression `{dyn}` appears near the start of `{target_name}`, breaking prefix prompt caching.",
                    f"동적 표현식 `{dyn}`이 `{target_name}` 앞단에 위치해 프롬프트 프리픽스 캐시가 매 요청 깨집니다.",
                )

    def visit_Assign(self, node: ast.Assign) -> None:
        if not self._func_stack:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self._check_module_level_prompt(target.id, node.value, node.lineno)
        else:
            # Check Anthropic params["system"] = plain_var when no cache_control in enclosing function
            for target in node.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "system"
                    and "anthropic" in self.filepath.lower()
                    and not self._func_has_cache_control()
                    and not isinstance(node.value, ast.List)
                ):
                    self._add(
                        "TL001",
                        node.lineno,
                        self._current_symbol(),
                        "Anthropic `params['system']` is assigned without `cache_control` content blocks (0% prompt caching).",
                        "Anthropic `params['system']`가 `cache_control` 블록 없이 할당되어 프롬프트 캐싱이 0%입니다.",
                    )
            # Check local f-string system prompt prefix buster
            for target in node.targets:
                if isinstance(target, ast.Name) and _is_prompt_var_name(target.id) and isinstance(node.value, ast.JoinedStr):
                    dyn = _check_joined_str_prefix(node.value, self.source)
                    if dyn:
                        self._add(
                            "TL002",
                            node.lineno,
                            self._current_symbol(),
                            f"Dynamic `{dyn}` injected near start of `{target.id}`, invalidating prompt cache prefix.",
                            f"`{target.id}` 앞단에 동적 변수 `{dyn}`가 들어가 프롬프트 캐시가 깨집니다.",
                        )
        self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> None:
        if self._file_uses_anthropic and not self._func_has_cache_control():
            keys_map = {}
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    keys_map[k.value] = v
            if "system" in keys_map and ("messages" in keys_map or "model" in keys_map):
                sys_val = keys_map["system"]
                if not isinstance(sys_val, ast.List):
                    self._add(
                        "TL001",
                        getattr(sys_val, "lineno", node.lineno),
                        self._current_symbol(),
                        "Anthropic request payload sets `'system'` without `cache_control` content blocks (0% prompt caching).",
                        "Anthropic 요청 딕셔너리에 `'system'`이 `cache_control` 블록 없이 설정되어 프롬프트 캐싱이 0%입니다.",
                    )
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if not self._func_stack and isinstance(node.target, ast.Name) and node.value is not None:
            self._check_module_level_prompt(node.target.id, node.value, node.lineno)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._func_stack.append(node)
        self._check_lightweight_frontier(node)
        self.generic_visit(node)
        self._func_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._func_stack.append(node)
        self._check_lightweight_frontier(node)
        self.generic_visit(node)
        self._func_stack.pop()

    def _check_lightweight_frontier(self, node: ast.AST) -> None:
        func_name = getattr(node, "name", "").lower()
        if not any(h in func_name for h in LIGHTWEIGHT_FUNC_HINTS):
            return
        for child in ast.walk(node):
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
                m = FRONTIER_MODEL_RE.search(child.value)
                if m:
                    self._add(
                        "TL007",
                        getattr(child, "lineno", getattr(node, "lineno", 1)),
                        getattr(node, "name", "<fn>"),
                        f"Frontier model `{m.group(0)}` hardcoded inside lightweight helper `{func_name}`.",
                        f"경량 작업 함수 `{func_name}`에 고가 플래그십 모델 `{m.group(0)}`이 하드코딩되어 있습니다.",
                    )
                    return

    def visit_For(self, node: ast.For) -> None:
        self._loop_stack.append(node)
        self.generic_visit(node)
        self._loop_stack.pop()

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._loop_stack.append(node)
        self.generic_visit(node)
        self._loop_stack.pop()

    def visit_While(self, node: ast.While) -> None:
        self._loop_stack.append(node)
        self.generic_visit(node)
        self._loop_stack.pop()

    def visit_Call(self, node: ast.Call) -> None:
        is_llm, dotted = _is_llm_call(node)
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        has_star_kwargs = any(k.arg is None for k in node.keywords)
        sym = self._current_symbol()

        if is_llm:
            # TL001: Anthropic messages.create(..., system=plain_str)
            if any(dotted.endswith(e) for e in ANTHROPIC_CALL_ENDINGS) and "system" in kw:
                sys_val = kw["system"]
                if not isinstance(sys_val, ast.List) and not self._func_has_cache_control():
                    self._add(
                        "TL001",
                        node.lineno,
                        sym,
                        f"`{dotted}(system=...)` passes a non-block system prompt without `cache_control`.",
                        f"`{dotted}(system=...)` 호출에 `cache_control` 블록이 없어 Anthropic 캐싱이 꺼져 있습니다.",
                    )
                elif isinstance(sys_val, ast.List) and not _has_cache_control_in_node(sys_val):
                    self._add(
                        "TL001",
                        node.lineno,
                        sym,
                        f"`{dotted}(system=[...])` omits `cache_control` on system content blocks.",
                        f"`{dotted}(system=[...])` 시스템 블록에 `cache_control` 설정이 빠져 있습니다.",
                    )

            # TL004 & TL008: LLM call inside a loop
            for loop in reversed(self._loop_stack):
                if isinstance(loop, (ast.For, ast.AsyncFor)):
                    loop_src = _source_segment_safe(self.source, loop.iter).lower()
                    fn_lower = sym.lower()
                    is_batch_chunk_loop = (
                        "batch" in fn_lower
                        or "chunk" in loop_src
                        or "batch_size" in loop_src
                        or "retry" in fn_lower
                    )
                    if not is_batch_chunk_loop:
                        self._add(
                            "TL004",
                            node.lineno,
                            sym,
                            f"N+1 LLM call `{dotted}()` inside a `for` loop repeats system prompt/query per item.",
                            f"`for` 반복문 내부에서 `{dotted}()`를 매 항목마다 호출(N+1)해 입력 토큰과 지연시간이 N배로 증가합니다.",
                        )
                    break
                if isinstance(loop, ast.While):
                    is_while_true = isinstance(loop.test, ast.Constant) and loop.test.value is True
                    loop_body_src = _source_segment_safe(self.source, loop).lower()
                    has_step_guard = any(
                        g in loop_body_src
                        for g in ("max_step", "max_iter", "max_turn", "max_retries", "max_calls", "budget", "limit")
                    )
                    if is_while_true and not has_step_guard:
                        self._add(
                            "TL008",
                            node.lineno,
                            sym,
                            f"Unbounded `while True` loop calls `{dotted}()` with no visible step/budget cap.",
                            f"스텝·예산 상한이 없는 `while True` 루프 안에서 `{dotted}()`를 호출해 무한 과금 위험이 있습니다.",
                        )
                    break

            # TL005: Missing max_tokens on direct SDK .create(...) call without **params unpacking
            is_direct_create = any(
                dotted.endswith(e) for e in (".messages.create", ".completions.create", ".responses.create")
            )
            if is_direct_create and not has_star_kwargs:
                has_cap = any(k in kw for k in ("max_tokens", "max_completion_tokens", "max_output_tokens"))
                if not has_cap:
                    self._add(
                        "TL005",
                        node.lineno,
                        sym,
                        f"`{dotted}()` has no `max_tokens`/`max_completion_tokens` cap.",
                        f"`{dotted}()` 호출에 `max_tokens`/`max_completion_tokens` 출력 상한이 없습니다.",
                    )

            # TL006: JSON requested in inline messages without response_format/tools
            if is_direct_create and not has_star_kwargs and "response_format" not in kw and "tools" not in kw:
                call_src = _source_segment_safe(self.source, node)
                if JSON_INSTRUCTION_RE.search(call_src):
                    self._add(
                        "TL006",
                        node.lineno,
                        sym,
                        f"`{dotted}()` asks for JSON in prompt text without `response_format` or `tools`.",
                        f"`{dotted}()`에서 프롬프트로 JSON을 요구하지만 `response_format`/`tools` 구조화 출력이 빠져 있습니다.",
                    )

            # TL002: Direct inline f-string system=... with dynamic prefix
            if "system" in kw and isinstance(kw["system"], ast.JoinedStr):
                dyn = _check_joined_str_prefix(kw["system"], self.source)
                if dyn:
                    self._add(
                        "TL002",
                        node.lineno,
                        sym,
                        f"Inline system prompt places dynamic `{dyn}` at the prefix, defeating prompt caching.",
                        f"인라인 system 프롬프트 앞단에 동적 변수 `{dyn}`가 들어가 프롬프트 캐시가 깨집니다.",
                    )

        self.generic_visit(node)


def scan_python_source(filepath: str, source: str, monthly_calls: int = 100_000) -> List[Finding]:
    try:
        tree = ast.parse(source, filename=filepath)
    except SyntaxError:
        return []
    visitor = _PythonLeakVisitor(filepath, source, monthly_calls)
    visitor.visit(tree)
    return visitor.findings


# Structural TypeScript / JavaScript scanner (stdlib regex + brace windowing)
_JS_ANTHROPIC_CREATE_RE = re.compile(r"messages\.create\s*\(\s*\{", re.MULTILINE)
_JS_OPENAI_CREATE_RE = re.compile(r"(?:chat\.completions|responses)\.create\s*\(\s*\{", re.MULTILINE)
_JS_FOR_LOOP_RE = re.compile(r"\b(?:for\s*\(|for\s+await\s*\(|\.\s*map\s*\(\s*async)", re.MULTILINE)
_JS_WHILE_TRUE_RE = re.compile(r"\bwhile\s*\(\s*true\s*\)", re.MULTILINE)
_JS_LLM_ANY_RE = re.compile(
    r"(?:messages\.create|completions\.create|responses\.create|generateText|generateObject|generateResponse)\s*\("
)
_JS_DYN_PREFIX_RE = re.compile(
    r"system\s*:\s*`[^`]{0,140}\$\{\s*(?:new\s+Date|Date\.now|crypto\.randomUUID|userId|sessionId|timestamp)",
    re.IGNORECASE,
)


def _line_of_offset(source: str, offset: int) -> int:
    return source.count("\n", 0, offset) + 1


def _extract_brace_block(source: str, start_idx: int, max_len: int = 2000) -> str:
    """Extract a balanced `{ ... }` block starting at or after start_idx."""
    open_pos = source.find("{", start_idx, start_idx + 120)
    if open_pos == -1:
        return source[start_idx : start_idx + 500]
    depth = 0
    end = min(len(source), open_pos + max_len)
    for i in range(open_pos, end):
        ch = source[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[open_pos : i + 1]
    return source[open_pos:end]


def scan_js_ts_source(filepath: str, source: str, monthly_calls: int = 100_000) -> List[Finding]:
    lines = source.splitlines()
    findings: List[Finding] = []
    seen: Set[Tuple[str, int]] = set()

    def add(code: str, lineno: int, symbol: str, detail_en: str, detail_ko: str) -> None:
        if (code, lineno) in seen:
            return
        seen.add((code, lineno))
        findings.append(
            Finding(
                rule_code=code,
                severity=RULES[code].severity,
                file=filepath,
                line=lineno,
                symbol=symbol,
                snippet=_snippet(lines, lineno),
                detail_en=detail_en,
                detail_ko=detail_ko,
                est_monthly_usd=scale_monthly_waste(code, monthly_calls),
            )
        )

    for m in _JS_ANTHROPIC_CREATE_RE.finditer(source):
        window = _extract_brace_block(source, m.start())
        lineno = _line_of_offset(source, m.start())
        if re.search(r"\bsystem\s*:", window) and "cache_control" not in window:
            add(
                "TL001",
                lineno,
                "messages.create",
                "Anthropic `messages.create({ system: ... })` omits `cache_control` blocks.",
                "Anthropic `messages.create({ system: ... })` 호출에 `cache_control` 블록이 없습니다.",
            )
        if not re.search(r"\bmax_tokens\s*:", window):
            add(
                "TL005",
                lineno,
                "messages.create",
                "Anthropic `messages.create()` omits explicit `max_tokens` cap.",
                "Anthropic `messages.create()` 호출에 `max_tokens` 상한이 빠져 있습니다.",
            )

    for m in _JS_OPENAI_CREATE_RE.finditer(source):
        window = _extract_brace_block(source, m.start())
        lineno = _line_of_offset(source, m.start())
        if not re.search(r"\b(?:max_tokens|max_completion_tokens|max_output_tokens)\s*:", window):
            add(
                "TL005",
                lineno,
                "completions.create",
                "OpenAI `.create()` call omits `max_tokens` / `max_completion_tokens` cap.",
                "OpenAI `.create()` 호출에 `max_tokens` / `max_completion_tokens` 상한이 없습니다.",
            )

    for m in _JS_DYN_PREFIX_RE.finditer(source):
        lineno = _line_of_offset(source, m.start())
        add(
            "TL002",
            lineno,
            "system",
            "Dynamic value interpolated at the start of system template literal, busting prompt cache.",
            "시스템 프롬프트 템플릿 앞단에 동적 값이 들어가 프롬프트 캐시가 깨집니다.",
        )

    for m in _JS_FOR_LOOP_RE.finditer(source):
        window = _extract_brace_block(source, m.start())
        if "batch" in window.lower() or "chunk" in window.lower():
            continue
        llm_m = _JS_LLM_ANY_RE.search(window)
        if llm_m:
            lineno = _line_of_offset(source, m.start() + llm_m.start())
            add(
                "TL004",
                lineno,
                "loop",
                "N+1 LLM API call detected inside loop / async `.map()`.",
                "반복문 또는 `async .map()` 내부에서 N+1 LLM API 호출이 감지되었습니다.",
            )

    for m in _JS_WHILE_TRUE_RE.finditer(source):
        window = _extract_brace_block(source, m.start())
        if _JS_LLM_ANY_RE.search(window) and not re.search(r"max(?:Steps|Iter|Turns|Retries)|budget|limit", window, re.I):
            lineno = _line_of_offset(source, m.start())
            add(
                "TL008",
                lineno,
                "while(true)",
                "Unbounded `while (true)` loop calls an LLM API without a visible step/budget cap.",
                "스텝·예산 상한이 없는 `while (true)` 루프 안에서 LLM API를 호출하고 있습니다.",
            )

    return findings


def scan_source(filepath: str, source: str, monthly_calls: int = 100_000) -> List[Finding]:
    ext = Path(filepath).suffix.lower()
    if ext == ".py":
        return scan_python_source(filepath, source, monthly_calls)
    if ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        return scan_js_ts_source(filepath, source, monthly_calls)
    return []


def iter_target_files(paths: Iterable[str], include_tests: bool = False) -> List[Path]:
    collected: List[Path] = []
    exts = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            if p.suffix.lower() in exts:
                collected.append(p)
            continue
        if not p.is_dir():
            continue
        for root, dirs, files in os.walk(p):
            dirs[:] = [
                d
                for d in sorted(dirs)
                if d not in DEFAULT_IGNORE_DIRS and (include_tests or d not in TEST_DIR_NAMES)
            ]
            for name in sorted(files):
                if not include_tests and (name.startswith("test_") or name.endswith((".test.ts", ".spec.ts", ".test.js"))):
                    continue
                fp = Path(root) / name
                if fp.suffix.lower() in exts:
                    collected.append(fp)
    return collected


def scan_path(paths: Iterable[str], monthly_calls: int = 100_000, include_tests: bool = False) -> List[Finding]:
    all_findings: List[Finding] = []
    for fp in iter_target_files(paths, include_tests=include_tests):
        try:
            text = fp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        all_findings.extend(scan_source(str(fp), text, monthly_calls=monthly_calls))
    all_findings.sort(key=lambda f: (-SEVERITY_RANK[f.severity], f.file, f.line, f.rule_code))
    return all_findings
