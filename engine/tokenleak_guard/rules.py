"""Rule catalog and finding data model for TokenLeak Guard."""

from dataclasses import asdict, dataclass
from typing import Dict, Optional


@dataclass(frozen=True)
class Rule:
    code: str
    severity: str  # "high" | "medium" | "low"
    title_en: str
    title_ko: str
    why_en: str
    why_ko: str
    fix_en: str
    fix_ko: str
    est_waste_per_100k_usd: float  # Conservative modeled monthly waste at 100k calls/mo


RULES: Dict[str, Rule] = {
    "TL001": Rule(
        code="TL001",
        severity="high",
        title_en="Anthropic system prompt sent without cache_control",
        title_ko="Anthropic 시스템 프롬프트에 cache_control 누락 (캐싱 0%)",
        why_en="Anthropic only caches system prompts passed as content blocks with cache_control={'type': 'ephemeral'}. Plain strings pay 100% input price on every call.",
        why_ko="Anthropic API는 system을 cache_control 블록으로 넘기지 않으면 프롬프트 캐싱이 0%로 동작해 매 호출마다 정적 토큰을 100% 재과금합니다.",
        fix_en='Pass system=[{"type": "text", "text": system_msg, "cache_control": {"type": "ephemeral"}}] after verifying traffic cadence <= TTL.',
        fix_ko='트래픽 간격(TTL) 검증 후 system=[{"type": "text", "text": system_msg, "cache_control": {"type": "ephemeral"}}] 블록 형식으로 변경하세요.',
        est_waste_per_100k_usd=950.0,
    ),
    "TL002": Rule(
        code="TL002",
        severity="high",
        title_en="Dynamic variable placed before static prompt prefix (cache buster)",
        title_ko="고정 프롬프트 앞단에 동적 변수 삽입 (캐시 적중률 파괴)",
        why_en="Prompt caches match strictly from byte 0. Placing timestamps, UUIDs, or user IDs at the start of a system prompt invalidates the entire prefix on every request.",
        why_ko="프롬프트 캐시는 0번 토큰부터 정확히 일치해야 적중합니다. 앞단에 날짜·UUID·user_id가 들어가면 뒤쪽 정적 지침 전체의 캐시가 매번 깨집니다.",
        fix_en="Move dynamic variables (timestamp, user_id, retrieved context) to the end of the system prompt or into the user message.",
        fix_ko="날짜·user_id·검색 문맥 등 동적 변수는 시스템 프롬프트 맨 뒤 또는 user 메시지로 이동하세요.",
        est_waste_per_100k_usd=680.0,
    ),
    "TL003": Rule(
        code="TL003",
        severity="medium",
        title_en="Import-time frozen datetime.now() inside prompt constant",
        title_ko="모듈 import 시점에 고정되는 datetime.now() 프롬프트 버그",
        why_en="Evaluating datetime.now() inside a module-level f-string freezes 'today' at server boot time and silently corrupts date-sensitive extractions.",
        why_ko="모듈 최상단 f-string에서 datetime.now()를 평가하면 장기 실행 서버에서 자정이 지나도 어제 날짜로 고정되는 프로덕션 버그가 발생합니다.",
        fix_en="Wrap the template in a helper function that injects the current date at request time (at the tail of the prompt to preserve caching).",
        fix_ko="요청 시점에 날짜를 계산하는 헬퍼 함수로 감싸고, 캐시 유지를 위해 날짜는 프롬프트 끝단에 배치하세요.",
        est_waste_per_100k_usd=0.0,
    ),
    "TL004": Rule(
        code="TL004",
        severity="high",
        title_en="N+1 LLM API call inside a loop",
        title_ko="반복문(for/map) 내부 N+1 순차 LLM API 호출",
        why_en="Calling an LLM once per item/document multiplies system-prompt + query input tokens by N and increases tail latency linearly.",
        why_ko="문서·항목마다 루프 안에서 LLM을 개별 호출하면 시스템 프롬프트와 쿼리가 N배 중복 과금되고 지연시간이 N배 늘어납니다.",
        fix_en="Batch up to 10-20 items into a single structured JSON call with per-ID fallback, or use provider Batch API (-50%) for async jobs.",
        fix_ko="항목 10~20개를 단일 JSON 호출로 배치 채점/처리(누락 ID 개별 폴백)하거나 비동기 작업은 Batch API(-50%)로 전환하세요.",
        est_waste_per_100k_usd=720.0,
    ),
    "TL005": Rule(
        code="TL005",
        severity="medium",
        title_en="LLM call missing max_tokens / max_completion_tokens cap",
        title_ko="LLM 호출에 max_tokens / max_completion_tokens 상한 누락",
        why_en="Output tokens cost 3x-5x more than input tokens. Unbounded responses allow runaway verbose generations or prompt-injection token drains.",
        why_ko="출력 토큰은 입력 대비 3~5배 비쌉니다. 출력 상한이 없으면 장황한 답변이나 프롬프트 인젝션으로 예기치 않은 과금이 발생합니다.",
        fix_en="Set an explicit max_tokens / max_completion_tokens budget calibrated to the p99 expected output length.",
        fix_ko="기대 출력 길이 p99에 맞춰 max_tokens 또는 max_completion_tokens 상한을 명시하세요.",
        est_waste_per_100k_usd=210.0,
    ),
    "TL006": Rule(
        code="TL006",
        severity="low",
        title_en="Prompt requests JSON without structured response_format",
        title_ko="JSON 응답을 요구하면서 response_format 미지정",
        why_en="Relying on prose instructions for JSON causes extra conversational preamble tokens and malformed JSON retries.",
        why_ko="프롬프트 텍스트로만 JSON을 지시하면 불필요한 서두 출력 토큰과 파싱 실패 재시도 비용이 누적됩니다.",
        fix_en='Pass response_format={"type": "json_object"} (or strict JSON schema / tool call) to eliminate prose wrapper tokens.',
        fix_ko='response_format={"type": "json_object"} 또는 JSON Schema/Tool calling을 적용해 불필요한 출력 토큰과 재시도를 줄이세요.',
        est_waste_per_100k_usd=140.0,
    ),
    "TL007": Rule(
        code="TL007",
        severity="medium",
        title_en="Frontier model hardcoded in lightweight classification/routing/reranking path",
        title_ko="경량 작업(분류·라우팅·리랭킹·추출)에 플래그십 고가 모델 하드코딩",
        why_en="Frontier models cost 10x-80x more than mini/haiku/flash tiers. Simple classification, tagging, or reranking rarely needs frontier reasoning.",
        why_ko="플래그십 모델은 경량 모델 대비 10~80배 비쌉니다. 분류·태깅·리랭킹·단순 추출은 Eval 검증 후 경량 모델로 전환하면 크게 절감됩니다.",
        fix_en="Benchmark a budget tier (Haiku / Mini / Flash) on 200 golden traces with a frontier fallback for low-confidence cases.",
        fix_ko="실트래픽 200건 Eval로 경량 모델(Haiku·Mini·Flash) 품질을 검증한 뒤 라우팅 + 저신뢰 폴백으로 전환하세요.",
        est_waste_per_100k_usd=840.0,
    ),
    "TL008": Rule(
        code="TL008",
        severity="high",
        title_en="Unbounded while-True agent loop invoking LLM without step cap",
        title_ko="종료 상한 없는 while True 에이전트 루프 내 LLM 호출",
        why_en="An unchecked agent retry/tool loop can burn thousands of dollars in minutes when a tool repeatedly returns errors.",
        why_ko="스텝·토큰 상한이 없는 에이전트 루프는 툴 에러 반복 시 몇 분 만에 수백만 원의 API 과금 폭탄을 일으킬 수 있습니다.",
        fix_en="Enforce a strict max_steps / max_iterations counter and cumulative token budget circuit breaker inside the loop.",
        fix_ko="루프에 max_steps 상한과 누적 토큰 예산 차단기(Circuit Breaker)를 반드시 추가하세요.",
        est_waste_per_100k_usd=500.0,
    ),
}

SEVERITY_RANK = {"high": 3, "medium": 2, "low": 1}


@dataclass
class Finding:
    rule_code: str
    severity: str
    file: str
    line: int
    symbol: str
    snippet: str
    detail_en: str
    detail_ko: str
    est_monthly_usd: float

    def to_dict(self, lang: str = "en") -> Dict[str, object]:
        rule = RULES[self.rule_code]
        data = asdict(self)
        data["title"] = rule.title_ko if lang == "ko" else rule.title_en
        data["fix"] = rule.fix_ko if lang == "ko" else rule.fix_en
        return data


def scale_monthly_waste(rule_code: str, monthly_calls: int = 100_000) -> float:
    base = RULES[rule_code].est_waste_per_100k_usd
    return round(base * max(0, monthly_calls) / 100_000.0, 2)


def get_rule(code: str) -> Optional[Rule]:
    return RULES.get(code)
