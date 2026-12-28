import { RATES, FX, MAX_BYTES, ASSUMPTIONS, AUDIT, estimate, benchmark, analyzeCSV, parseCSV, ScanError } from './engine.js';

// Standalone demo estimates matching pareto-report.html (sample_traces.jsonl, mode: simulated).
export const DEMO_CPK = 28.84;
export const STRATEGIES = {
  conservative: { cpk: 14.99, quality: 100.0, schema: 100, p95: -21.7 },
  balanced:     { cpk: 7.77, quality: 99.4, schema: 100, p95: -30.6 },
  aggressive:   { cpk: 5.99, quality: 98.6, schema: 100, p95: -46.9 }
};

export function evaluateStrategy({ cpk, quality, schema, p95 }) {
  const savings = (DEMO_CPK - cpk) * 100 / DEMO_CPK;
  const gates = { schema: schema >= 99.5, quality: quality >= 98, latency: p95 <= 10, cost: savings >= 15 };
  return { savings, gates, passed: Object.values(gates).every(Boolean) };
}

// Drafts contain only explicit form fields. Keep the localized option label in every format.
export function intakeDraft(subject, fields) {
  const values = { request: subject };
  const lines = [subject, ''];
  for (const field of fields) {
    const value = field.name === 'mode' ? field.selectedOptions[0].textContent : field.value.trim();
    values[field.name] = value;
    lines.push(field.labels[0].querySelector('span').textContent + ' — ' + value);
  }
  const text = lines.join('\r\n');
  return {
    text,
    json: JSON.stringify(values, null, 2),
    email: 'mailto:developer.ohead@gmail.com?subject=' + encodeURIComponent(subject) + '&body=' + encodeURIComponent(text)
  };
}

// Large local exports are parsed off the UI thread. Only aggregate totals
// cross back to the page, never the original rows or project identifiers.
if (typeof document !== 'undefined') {
  init();
} else if (typeof self !== 'undefined') {
  self.onmessage = async ({ data: file }) => {
    try { self.postMessage({ data: parseCSV(await file.text()) }); }
    catch (error) { self.postMessage({ error: error.code || 'file', row: error.row }); }
  };
}

function init() {
  const $ = selector => document.querySelector(selector);
  const all = selector => [...document.querySelectorAll(selector)];
  const icon = id => `<svg class="ic" aria-hidden="true"><use href="#${id}"/></svg>`;
  const number = n => n.toLocaleString('en-US', { maximumFractionDigits: 2 });
  const money = n => n.toLocaleString('en-US', { style: 'currency', currency: 'USD' });
  const won = n => '₩' + number(n);
  const pct = n => n.toFixed(1) + '%';
  const ratio = (a, b) => b ? pct(100 * a / b) : '—';
  const ref = 'mem0ai/mem0@01e7109';
  const models = Object.keys(RATES).filter(id => RATES[id].cheapAlt);
  const sampleNames = { openai: 'OpenAI', anthropic: 'Anthropic' };
  const quick = { model: 'claude-sonnet-5-5', calls: 100000, system: 3000, context: 1200,
    output: 300, cache: 10, routing: 30, phatic: 10, docs: 0, searches: 50000 };
  const assumptions = { ...ASSUMPTIONS };
  let lang = 'ko', tab = 'upload', auditModel = AUDIT.model, fx = FX;
  let data = null, sample = '', result, selected, error = null, busy = false, worker, job = 0;
  let timer;
  const t = (ko, en) => lang === 'ko' ? ko : en;
  const audited = () => tab === 'audit' || (tab === 'upload' && !data);
  const imported = () => tab === 'upload' && data;
  const disclaimer = () => t('추정치입니다. 최종 성공보수는 적용 전후 각 7일의 공급사 사용량에 기존 단가를 적용해 요청 1,000건당 비용으로 정산합니다.',
    'Estimates only. Final fees use provider usage per 1,000 requests over seven days before and after rollout, priced at the original rates.');
  const terms = () => t('절감률 15% 미만 또는 Eval 미달 시 ₩0 · 성공 시 검증된 월 절감액 1개월분. 국내 공급가액 상한 ₩1,500만 + VAT, 해외 상한 $10,000.',
    'Pay $0 if savings fall below 15% or an eval fails. Otherwise pay one month of verified savings, capped at $10,000 internationally or ₩15 million before VAT in Korea.');
  const fees = () => {
    const domestic = result.percent < 15 ? 0 : Math.min(15000000, result.krw.savings);
    return { domestic: won(domestic), international: money(result.fee) };
  };
  const labels = () => ({
    current: t('현재 월 비용', 'Current monthly cost'), optimized: t('최적화 후 월 비용', 'Optimized monthly cost'),
    savings: t('월 절감액', 'Monthly savings'), annual: t('연간 절감액', 'Annual savings')
  });
  const source = () => {
    if (tab === 'quick') return t('빠른 추정', 'Quick estimate') + ' · ' + RATES[quick.model].name;
    if (imported()) return (sample ? sampleNames[sample] + t(' 샘플', ' sample') : t('내 CSV', 'Your CSV')) + ' · ' + number(data.count) + t('행', ' rows');
    return (tab === 'audit' ? t('추정치 · ', 'Estimate · ') : t('예시 · ', 'Example · ')) + 'mem0ai/mem0';
  };
  function errors(e) {
    const messages = {
      empty: t('사용량이나 비용 데이터가 없습니다.', 'No usage or cost data found.'),
      syntax: t('CSV 따옴표 형식을 확인하세요.', 'Check the CSV quotation marks.'),
      encoding: t('UTF-8로 저장한 CSV가 필요합니다.', 'Save the CSV as UTF-8.'),
      size: t('파일은 최대 20 MB, 셀은 최대 100만 자까지 지원합니다.', 'Limit the file to 20 MB and each cell to 1 million characters.'),
      headers: t('열 이름을 인식할 수 없거나 중복되었습니다. CSV 형식 안내를 확인하세요.', 'Missing or duplicate columns. Check the CSV format guide.'),
      width: t('헤더와 데이터의 열 개수가 다릅니다.', 'Column count does not match the header.'),
      numeric: t('토큰과 요청 수에는 음이 아닌 정수, 비용에는 음이 아닌 USD 숫자를 입력하세요.', 'Use non-negative whole token and request counts and non-negative USD costs.'),
      model: t('지원하지 않거나 누락된 모델입니다. 해당 행에 USD 비용을 추가하세요.', 'Unknown or missing model. Add a billed USD cost for this row.'),
      pricing: t('경량 모델의 캐시 요금은 USD 청구액이 필요합니다.', 'Include billed USD for cached usage on small models.'),
      currency: t('USD로 청구된 CSV만 지원합니다.', 'Only USD billing exports are supported.'),
      cache: t('캐시 토큰 수가 전체 입력보다 많습니다.', 'Cache tokens exceed total input tokens.'),
      range: t('표시된 입력값의 범위를 확인하세요. 비율은 0~100%입니다.', 'Check the highlighted fields. Percentages must be between 0 and 100.'),
      emptyTokens: t('한 가지 이상의 토큰 수를 입력하세요.', 'Enter a positive token count in at least one field.'),
      file: t('CSV를 읽을 수 없습니다. 파일과 형식을 확인하세요.', 'Could not read the CSV. Check the file and format.')
    };
    return (e.row ? t(`${e.row}행 · `, `Row ${e.row} · `) : '') + (messages[e.code] || messages.file);
  }
  function status(e) {
    error = e;
    $('#error').hidden = !e;
    $('#error').textContent = e ? errors(e) + (tab === 'upload' && result
      ? t(' 아래는 이전 결과입니다.', ' The previous results are still shown below.') : '') : '';
  }

  const fieldNames = () => ({
    model: t('공급사 / 모델', 'Provider / Model'), calls: t('월 LLM 호출 수', 'Monthly LLM calls'),
    system: t('평균 시스템 프롬프트 토큰', 'Avg. system prompt tokens'),
    context: t('평균 사용자 + 문맥 토큰', 'Avg. user + context tokens'),
    output: t('평균 출력 토큰', 'Avg. output tokens'),
    cache: t('현재 시스템 캐시 적중률 (%)', 'Current system cache hits (%)'),
    routing: t('경량 모델 전환 가능 비율 (%)', 'Simple / routable tasks (%)'),
    phatic: t('인사·중복 대화 비율 (%)', 'Phatic / duplicate turns (%)'),
    docs: t('검색당 재정렬 문서 수 (선택)', 'Reranker docs / search (optional)'),
    searches: t('월 재정렬 검색 수', 'Monthly reranked searches'),
    systemShare: t('입력 중 고정 프롬프트 비율 (%)', 'Reusable share of input (%)')
  });
  function modelSelect(ids, chosen) {
    return `<label>${fieldNames().model}<select name="model">${ids.map(id => `<option value="${id}" ${id === chosen ? 'selected' : ''}>${RATES[id].name}</option>`).join('')}</select></label>`;
  }
  function fields(state) {
    const names = fieldNames();
    return Object.entries(state).map(([key, value]) => {
      if (key === 'model') return modelSelect(models, value);
      const percent = ['cache', 'phatic', 'routing', 'systemShare'].includes(key);
      const integer = ['calls', 'docs', 'searches'].includes(key);
      const max = percent ? 100 : key === 'docs' ? 1000 : integer ? 1e10 : 1e7;
      return `<label ${key === 'searches' && state.docs <= 1 ? 'hidden' : ''}>${names[key]}
        <input name="${key}" type="number" inputmode="${integer ? 'numeric' : 'decimal'}" min="${key === 'calls' ? 1 : 0}" max="${max}" step="${integer ? 1 : 'any'}" value="${Number.isFinite(value) ? value : ''}" ${key === 'docs' ? '' : 'required'}></label>`;
    }).join('');
  }
  const workload = () => t('월 memory.add() 100,000회 · LLMReranker 검색 50,000회 · 검색당 20건 · 시스템 8,413토큰 · 인사 25% · 캐시 0% → 90%',
    '100,000 memory.add() calls and 50,000 LLMReranker searches per month · 20 docs/search · 8,413 system tokens · 25% greetings · 0% → 90% cache hits');
  function renderInputs() {
    $('#quick').innerHTML = `<div class="fields">${fields(quick)}</div>
      <small>${t('입력 즉시 계산합니다. 재정렬 검색은 월 LLM 호출에 별도로 더합니다. 사용하지 않으면 문서 수를 0으로 두세요.',
        'Estimates update as you type. Reranking adds calls to the monthly total. Leave docs at 0 to exclude it.')}</small>`;
    $('#assumptions .fields').innerHTML = fields(assumptions);
    $('#tab-audit').title = ref + t(' 실제 코드 감사 워크로드', ' Real Audited Workload');
    $('#audit').innerHTML = `<div><strong>${ref}</strong> <span class="tag">${t('실제 코드 감사', 'Real audited workload')}</span>
      <p>${workload()}</p><a class="inline" href="#case">${t('패치 상세 보기', 'Preview patch')} · 10 ${t('파일', 'files')} <b>+250 / −51</b> ${icon('down')}</a></div>${modelSelect(models.slice(0, 3), auditModel)}`;
  }
  function updateUpload() {
    const banner = $('.import-status');
    banner.hidden = !data && !busy;
    $('#assumptions').hidden = !data || busy || data.groups.every(([id]) => !RATES[id]?.cheapAlt);
    if (busy) {
      banner.querySelector('span').textContent = t('CSV 분석 중…', 'Reading CSV…');
    } else if (data) {
      banner.querySelector('span').textContent = source() + ' · ' +
        t(`청구액 ${number(data.explicit)}행, 단가 계산 ${number(data.count - data.explicit)}행 · 파일 전체를 한 달로 계산`,
          `${number(data.explicit)} billed, ${number(data.count - data.explicit)} priced from tokens · Whole file treated as one month`);
    }
  }
  function fixInfo() {
    const low = t('낮음', 'Low'), medium = t('보통', 'Medium');
    const code = audited();
    const routes = result.stats.models.filter(id => RATES[id].cheapAlt).map(id => RATES[id].cheapAlt).join(', ');
    return {
      caching: [t('프롬프트 캐싱', 'Prompt caching'), low, 'cache',
        code ? t('8,413토큰 고정 프롬프트를 분리하고 Anthropic에 cache_control을 설정합니다. OpenAI는 prompt_cache_key로 같은 접두사를 재사용합니다.',
          'Isolate the 8,413-token prefix. Set cache_control for Anthropic or prompt_cache_key for OpenAI to reuse the same prefix.')
          : t('고정 지침을 맨 앞에 두고 동적 문맥은 뒤로 옮깁니다. Anthropic은 cache_control, OpenAI는 prompt_cache_key로 적중률을 확인하세요.',
            'Put stable instructions first and dynamic context last. Test cache_control on Anthropic or prompt_cache_key on OpenAI and measure hit rates.'),
        'mem0/llms/anthropic.py · mem0/llms/openai.py'],
      batching: [t('N+1 배치 처리', 'N+1 batching'), medium, 'batch',
        code ? t('batch_scoring=True로 후보 20개를 JSON 한 번에 채점합니다. 검색당 호출 20 → 1회, 입력 6,740 → 1,338토큰. 파싱 실패 시 개별 호출로 복구합니다.',
          'Enable batch_scoring=True to score 20 candidates in one JSON call. Calls drop from 20 to 1 and input from 6,740 to 1,338 tokens per search. Fall back on malformed JSON.')
          : t('검색별 문서를 최대 20개씩 묶어 ID와 점수를 JSON으로 받습니다. 누락된 ID는 개별 재시도하세요.',
            'Score up to 20 docs per search in one JSON response keyed by ID. Retry missing IDs individually.'),
        'mem0/reranker/llm_reranker.py'],
      skip: [t('인사·중복 호출 생략', 'Phatic / duplicate skip'), low, 'skip',
        code ? t('skip_trivial_messages=True로 단순 인사는 저장만 하고 임베딩과 LLM 호출은 생략합니다. 숫자·URL·사실이 포함된 문장은 유지합니다.',
          'Set skip_trivial_messages=True to store greetings without embedding or LLM calls. Preserve messages with numbers, URLs, or facts.')
          : t('요청 ID로 재시도를 중복 제거하고 단순 인사는 로컬로 처리합니다. 사실이나 숫자가 있는 메시지는 원래 경로로 보냅니다.',
            'Deduplicate retries by request ID and handle greetings locally. Keep messages containing facts or numbers on the original path.'),
        'mem0/memory/main.py · mem0/memory/utils.py'],
      compact: [t('문맥 압축', 'Compact context'), low, 'compact',
        code ? t('compact_extraction_prompt=True로 비어 있는 요약·메모리와 중복 날짜를 제거합니다. 활성 요청당 문맥은 650 → 590토큰입니다.',
          'Set compact_extraction_prompt=True to omit empty summaries, memories and duplicate dates. Active context falls from 650 to 590 tokens.')
          : t('빈 섹션과 중복 검색 결과를 제거하고 이전 메시지에 토큰 예산을 설정합니다. 변경 전후 답변 품질을 비교하세요.',
            'Omit empty sections and repeated retrievals. Limit history with a token budget and compare answer quality before rollout.'),
        'mem0/configs/prompts.py'],
      routing: [t('모델 라우팅', 'Model routing'), medium, 'git',
        t('분류·추출 작업을 경량 모델로 전환하고 검증 실패 시 원래 모델로 재시도합니다.', 'Route simple classification and extraction tasks to smaller models. Retry validation failures on the original model.') + (routes ? ' ' + routes : '')]
    };
  }
  function entries() {
    const info = fixInfo();
    return Object.entries(result.breakdown).sort((a, b) => b[1] - a[1]).map(([key, value]) => {
      const [name, difficulty, symbol, detail, path] = info[key];
      return { key, value, name, difficulty, symbol, detail, path, drop: ratio(value, result.current) };
    });
  }
  function methodology() {
    if (audited()) return `${ref} · ${RATES[auditModel].name} · ${workload()}. ` +
      t('코드 감사에 기반한 비용 시뮬레이션입니다. 실제 청구액과 다를 수 있습니다.', 'A cost simulation based on the code audit. Actual bills may vary.');
    const state = imported() ? assumptions : quick;
    const values = Object.entries(state).filter(([k]) => k !== 'model' && (k !== 'searches' || quick.docs > 1))
      .map(([key, value]) => fieldNames()[key] + ' ' + number(value)).join(' · ');
    const basis = imported() ? t('CSV 전체를 한 달로 가정하며 청구액을 단가보다 우선합니다. 고정 입력은 캐시 토큰 이상으로 잡습니다. 재정렬은 제외합니다.',
      'One file represents one month. Billed USD overrides list prices. Reusable input is at least the cached volume. Batching is excluded.')
      : t('캐시가 켜져 있으면 미적중분에 쓰기 단가를 적용합니다.', 'When caching is active, misses are billed as writes.');
    return [basis, values + '.', t('고정 입력 적중률 90%와 나머지 문맥 10% 축소를 가정합니다. 캐싱, 호출 생략, 문맥 압축, 경량 모델 전환 순으로 중복 없이 계산합니다.',
      'Assumes 90% prefix hits and 10% less remaining context. Caching, skipped calls, compression and routing apply sequentially to avoid double counting.')].filter(Boolean).join(' ');
  }
  function metrics() {
    const s = result.stats;
    return [
      [t('월 API 요청', 'Monthly API requests'), s.requests == null ? '—' : number(s.requests)],
      [t('입력 토큰', 'Input tokens'), s.tokens ? number(s.tokens) : '—'],
      [t('캐시 적중 / 미적중', 'Cached / uncached'), s.tokens ? ratio(s.reads, s.tokens) + ' / ' + ratio(s.tokens - s.reads, s.tokens) : '—'],
      [t('고성능 모델 지출 비중', 'Frontier spend share'), ratio(s.frontier, result.current)],
      [t('경량 전환 가능 지출 추정', 'Est. routable spend'), ratio(s.eligible, result.current)]
    ];
  }
  function caveats() {
    const s = result.stats;
    const warnings = [];
    if (s.unmodeled) warnings.push(t(`경량 모델, 토큰 정보가 없거나 단가가 없는 항목 ${money(s.unmodeled)}는 비용에만 포함했습니다.`,
      `${money(s.unmodeled)} in small models or items without rates or usage is included in spend only.`));
    if (s.tokens && s.hasCache === false) warnings.push(t('캐시 읽기 열이 없어 0%로 가정합니다.', 'No cache-read column. Assumes 0% hits.'));
    return warnings;
  }
  function waterfall(items) {
    let balance = result.current;
    const scale = value => result.current ? Math.max(0, 100 * value / result.current) : 0;
    const track = (left, width) => `<span class="track"><i data-left="${scale(left)}" data-width="${scale(width)}"></i></span>`;
    const bar = (label, value) => `<div class="bar total"><span>${label}</span>${track(0, value)}<b>${money(value)}</b></div>`;
    const steps = items.map(({ key, name, value }) => {
      balance -= value;
      return `<button class="bar step" data-step="${key}" aria-pressed="${key === selected}">
        <span>${name}</span>${track(balance, value)}
        <b>${value > 0 ? '−' : ''}${money(value)}</b></button>`;
    }).join('');
    return `<div class="panel waterfall"><div class="chart-head"><h3>${t('항목별 비용 절감', 'Savings waterfall')}</h3><small>${t('월 기준 · USD', 'Monthly · USD')}</small></div>
      <div class="bars">${bar(t('현재 비용', 'Current'), result.current)}${steps}${bar(t('최적화 후', 'Optimized'), result.optimized)}</div>
      <div id="insight" aria-live="polite"></div></div>`;
  }
  function selectStep(key) {
    selected = key;
    all('[data-step]').forEach(b => b.setAttribute('aria-pressed', b.dataset.step === key));
    all('.fix').forEach(f => f.classList.toggle('active', f.id === 'fix-' + key));
    const items = entries();
    const index = items.findIndex(e => e.key === key);
    const item = items[index];
    const remaining = items.slice(0, index + 1).reduce((total, e) => total - e.value, result.current);
    const after = t('누적 적용 후', 'Running cost');
    $('#insight').innerHTML = item.value ? `${icon(item.symbol)} <div><strong>${item.name} · ${item.drop}</strong> ${t('절감', 'reduction')} · ${after} ${money(Math.max(0, remaining))}<p>${item.detail}</p></div>`
      : `${icon('info')}<div>${item.name} · ${t('지금 입력한 조건으로는 추가 절감액을 산정하지 않았습니다.', 'No incremental savings projected with the current inputs.')}</div>`;
  }
  function insights() {
    const s = result.stats;
    const hit = s.tokens ? 100 * s.reads / s.tokens : 0;
    return `<div class="panel stats"><h3>${t('사용량 분석', 'Usage profile')}</h3>
      <dl>${metrics().map(([name, value], i) => `<div><dt>${name}</dt><dd>${value}</dd>
      ${i === 2 && s.tokens ? `<div class="meter"><span data-width="${hit}"></span></div>` : ''}</div>`).join('')}</dl>
      ${caveats().map(note => `<p class="warning">${note}</p>`).join('')}
      <details id="method"><summary>${t('계산 기준과 모델 단가', 'Assumptions and rates')}</summary><p>${methodology()}</p>
      ${s.models.length ? `<p>${t('100만 토큰당 USD · 입력 / 출력 / 캐시 읽기 / 쓰기', 'USD per 1M tokens · Input / output / cache read / write')}</p>
        ${s.models.map(id => {
          const r = RATES[id];
          return `<p><b>${r.name}</b><br>${[r.in, r.out, r.in * r.cacheRead, r.in * r.cacheWrite].map(v => v ? money(v) : '—').join(' / ')}</p>`;
        }).join('')}` : ''}</details></div>`;
  }
  function fixes(items) {
    const positive = items.filter(e => e.value > 0);
    if (!positive.length) return `<p class="panel empty">${t('현재 정보로 산정된 절감액이 없습니다. 모델과 토큰이 포함된 사용량 CSV 또는 빠른 추정기를 사용하세요.',
      'No savings projected with these inputs. Try a usage CSV with model and token data or use the estimator.')}</p>`;
    return `<div class="section-title"><h2>${t('우선순위별 개선안', 'Prioritized fixes')}</h2><small>${t('월 절감액이 큰 순서', 'Ranked by monthly savings')}</small></div>
      <div class="fixes">${positive.map(({ key, name, symbol, value, detail, difficulty, drop, path }, i) => `
        <article class="panel fix" id="fix-${key}">
          <div class="fix-title"><span class="fix-icon">${icon(symbol)}</span><h3>${i + 1}. ${name}</h3>
            <small>${t('난이도', 'Effort')} · ${difficulty}</small></div>
          <strong>−${money(value)} <span class="tag">${icon('down')}${drop}</span></strong>
          <p>${detail}</p>${audited() ? `<code>${path}</code>` : ''}
        </article>`).join('')}</div>`;
  }
  function showResults() {
    const items = entries();
    const keepOpen = $('#method')?.open;
    $('#results').hidden = false;
    $('#source').textContent = source();
    $('#fx').title = t('달러당 원화 환율 변경', 'Change KRW per USD');
    $('#fx').innerHTML = t('환율', 'FX') + ' <b>₩' + number(fx) + '</b>' + icon('pencil');
    const icons = ['wallet', 'target', 'trend', 'calendar'];
    $('#report').innerHTML = `<p class="print-note">${methodology()} · 1 USD = ${won(fx)}</p>
      <div class="panel kpis">${Object.entries(labels()).map(([k, label], i) => `
      <div class="kpi ${k}"><div>${icon(icons[i])}${label}${k === 'savings' ? `<span class="tag">${icon('down')}${pct(result.percent)}</span>` : ''}</div>
        <strong>${money(result[k])}</strong><small>${won(result.krw[k])}</small></div>`).join('')}</div>
      <div class="analysis">${waterfall(items)}${insights()}</div>${fixes(items)}
      <p class="disclaimer">${icon('info')}${disclaimer()}</p>`;
    // Assign only numeric CSSOM properties, so markup needs no inline-style CSP exception.
    all('#report [data-width]').forEach(el => {
      el.style.width = el.dataset.width + '%';
      if (el.dataset.left) el.style.left = el.dataset.left + '%';
      if (Number(el.dataset.width) > 0) el.style.minWidth = '2px';
    });
    $('#method').open = !!keepOpen;
    selectStep(items.some(e => e.key === selected) ? selected : items[0].key);
    renderFee();
  }
  function renderFee() {
    const fee = result && fees();
    $('#fee').innerHTML = `${result ? `<small>${t('평가 통과 시 예상 성공보수', 'Est. fee if all gates pass')} · ${source()}</small>
      <strong>${lang === 'ko' ? fee.domestic : fee.international}</strong>
      <small>${t('국내 공급가액 · VAT 별도 / 해외 ' + fee.international, 'International / Korea ' + fee.domestic + ' before VAT')}</small>` : ''}<p>${terms()}</p><small>${disclaimer()}</small>`;
  }
  function compute() {
    try {
      result = audited() ? benchmark(auditModel, fx) : imported() ? analyzeCSV(data, assumptions, fx) : estimate(quick, fx);
    } catch (e) {
      status(e);
      result = null;
      $('#results').hidden = true;
      renderFee();
      return;
    }
    status(null);
    showResults();
  }
  let strategy = 'balanced';
  const choices = all('[data-strategy]');
  const strategyName = key => choices.find(b => b.dataset.strategy === key).querySelector('strong').textContent;

  // The chart plots only the three shortlisted candidates and the original workload.
  function paretoChart() {
    const x = cost => 54 + 380 * cost / DEMO_CPK;
    const y = quality => 30 + 64 * (100 - quality);
    const points = Object.entries(STRATEGIES);
    return `<div class="frontier">
      <h3>${t('품질 유지율과 요청 1,000건당 비용', 'Quality parity vs. cost per 1,000 requests')}</h3>
      <svg viewBox="0 0 472 226" role="img" aria-label="${t('가로축은 CPK, 세로축은 품질 유지율입니다. 초록색 영역은 비용과 품질 기준을 통과합니다.', 'Horizontal axis shows CPK and vertical axis shows quality parity. Green marks the cost and quality targets.')}">
        <rect x="54" y="16" width="${x(DEMO_CPK * .85) - 54}" height="${y(98) - 16}" fill="#ecfdf5"/>
        ${[98,99,100].map(v => `<path d="M54 ${y(v)}H450" class="gridline"/><text x="44" y="${y(v)+5}" text-anchor="end">${v}%</text>`).join('')}
        ${[0,.25,.5,.75,1].map(part => `<path d="M${x(DEMO_CPK * part)} 16V190" class="gridline"/><text x="${x(DEMO_CPK * part)}" y="212" text-anchor="middle">$${(DEMO_CPK * part).toFixed(0)}</text>`).join('')}
        <path d="M54 16V190H450" fill="none" stroke="#9DB0C1"/>
        <path d="M${x(DEMO_CPK * .85)} 16V${y(98)}H54" stroke="#55AD90" stroke-dasharray="4 4" fill="none"/>
        <circle cx="${x(DEMO_CPK)}" cy="${y(100)}" r="5" fill="#64748B"/>
        <text x="434" y="16" text-anchor="end">${t('기존', 'Baseline')}</text>
        <polyline points="${points.map(([,p]) => x(p.cpk) + ',' + y(p.quality)).join(' ')}" fill="none" stroke="#059669" stroke-width="2"/>
        ${points.map(([key,p]) => `<g transform="translate(${x(p.cpk)} ${y(p.quality)})">
          ${key === strategy ? '<circle r="13" fill="#059669" opacity=".18"/>' : ''}
          <circle r="6" stroke="#047857" stroke-width="2" fill="${key === strategy ? '#059669' : 'white'}"/>
          <text class="plot-name" x="15" y="5">${strategyName(key)}</text></g>`).join('')}
      </svg>
    </div>`;
  }

  function renderStrategy() {
    const candidate = STRATEGIES[strategy];
    const { savings, gates } = evaluateStrategy(candidate);
    const delta = (candidate.p95 > 0 ? '+' : '') + pct(candidate.p95);
    const descriptions = {
      conservative: t('기존 모델을 유지하고 고정 프롬프트 캐싱과 중복 제거를 적용합니다.', 'Keep the original model, cache stable prompts and remove duplicate requests.'),
      balanced: t('캐싱과 배치에 경량 라우팅을 더하고, 확신이 낮은 답변은 기존 모델로 재시도합니다.', 'Combine caching and batching with routing. Retry uncertain replies on the original model.'),
      aggressive: t('더 많은 요청을 경량 모델로 보내고 검색 문맥을 줄입니다. 품질 기준까지 여유가 0.2%p입니다.', 'Route more requests to a smaller model and trim retrieved context. Quality clears the cutoff by 0.2 points.')
    };
    const metrics = [
      [t('기존 CPK', 'Baseline CPK'), money(DEMO_CPK)],
      [t('변경 후 CPK', 'New CPK'), money(candidate.cpk)],
      [t('CPK 절감률', 'CPK savings'), pct(savings)],
      [t('p95 지연 변화', 'p95 latency Δ'), delta]
    ];
    const checks = [
      [t('스키마 유효성', 'Schema validity'), '≥ 99.5%', pct(candidate.schema), gates.schema],
      [t('이중 심판 품질', 'Dual-judge quality'), '≥ 98%', pct(candidate.quality), gates.quality],
      [t('p95 지연 변화', 'p95 latency Δ'), '≤ +10%', delta, gates.latency],
      [t('실질 CPK 절감', 'True CPK savings'), '≥ 15%', pct(savings), gates.cost]
    ];
    choices.forEach(b => b.setAttribute('aria-pressed', b.dataset.strategy === strategy));
    $('#scenario').innerHTML = `
      <p class="strategy-summary"><b>${strategyName(strategy)}</b> · ${descriptions[strategy]}</p>
      <dl class="preview-kpis">${metrics.map(([label,value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join('')}</dl>
      <div class="evaluation">
        ${paretoChart()}
        <div class="gates">
          <h3>${t('4단계 평가 기준', 'Four eval gates')}</h3>
          <ul>${checks.map(([label, threshold, value, pass]) => `<li>
            <span>${label} <small>${threshold}</small></span><b>${value}</b>
            <span class="tag ${pass ? '' : 'blocked'}">${icon(pass ? 'check' : 'close')}${pass ? t('통과','Pass') : t('탈락','Fail')}</span></li>`).join('')}
          </ul>
          <small>${t('실질 CPK에 캐시 쓰기, 라우팅, 실패 후 재시도 비용을 포함합니다.', 'True CPK includes cache writes, routing and fallback retries.')}</small>
        </div>
      </div>`;
  }
  choices.forEach(button => button.onclick = () => {
    strategy = button.dataset.strategy;
    renderStrategy();
  });
  $('#copy-yaml').onclick = () => copy($('#guard-yaml').textContent);

  function renderCase() {
    const cases = models.slice(0, 3);
    const descriptions = [
      t('고정 프롬프트 캐싱', 'Cache the static prefix'), t('재정렬 20회 → 1회', 'Batch 20 scores into one call'),
      t('단순 인사 생략', 'Skip greetings'), t('빈 문맥 제거', 'Omit empty context')
    ];
    $('#case').innerHTML = `<div class="case-head"><div><div class="eyebrow">${t('실전 감사 사례', 'Case study')} #01</div>
      <h2><a href="https://github.com/mem0ai/mem0/tree/01e7109" target="_blank" rel="noopener noreferrer">${ref} ${icon('external')}</a></h2></div>
      <button class="btn" id="load-audit">${icon('git')}${t('실제 감사 워크로드 불러오기', 'Load real audited workload')}</button></div>
      <p>${workload()}</p>
      <table class="case-table">
        <thead><tr><th scope="col">${t('모델별 시뮬레이션', 'Model simulation')}</th>
          <th scope="col">${t('현재 월 비용', 'Before')}</th><th scope="col">${t('최적화 후', 'After')}</th>
          <th scope="col">${t('월 절감액', 'Saved / mo')}</th><th scope="col">${t('절감률', 'Reduction')}</th></tr></thead>
        <tbody>${cases.map(id => {
          const r = benchmark(id);
          return `<tr><th scope="row">${RATES[id].name}</th>
            <td>${money(r.current)}</td><td>${money(r.optimized)}</td>
            <td>${money(r.savings)}</td><td><strong>−${pct(r.percent)}</strong></td></tr>`;
        }).join('')}</tbody>
      </table>
      <div class="patch"><b>10 ${t('파일', 'files')}</b><b>+250 / −51 LOC</b><b>${icon('check')} 8/8 ${t('테스트 통과', 'tests passed')}</b></div>
      <p>${descriptions.join(' · ')}</p><p><b>${t('자정 날짜 버그', 'Midnight date bug')}</b> — ${t('모듈을 불러올 때 고정되던 날짜를 요청마다 get_fact_retrieval_prompt()에서 계산하도록 수정했습니다.',
        'The patch evaluates the date in get_fact_retrieval_prompt() on every request so long-running servers roll over at midnight.')}</p>
      <div class="evidence">
        <a href="https://github.com/mem0ai/mem0/pull/8485" target="_blank" rel="noopener noreferrer"><span>#8485 · LLMReranker batch_scoring ${t('초안 PR · pytest 49/49 통과', 'Draft PR · 49/49 pytest passed')}</span>${icon('external')}</a>
        <a href="https://github.com/mem0ai/mem0/issues/8484" target="_blank" rel="noopener noreferrer">${t('이슈', 'Issue')} #8484 ${icon('external')}</a>
        <a href="https://github.com/tokenleak-patroll/tokenleak-patroll.github.io" target="_blank" rel="noopener noreferrer">${t('전체 패치와 감사 저장소', 'Full patch & audit repo')}${icon('external')}</a>
      </div>`;
    const columns = all('.case-table thead th');
    all('.case-table td').forEach(cell => { cell.dataset.label = columns[cell.cellIndex].textContent; });
  }
  function brief() {
    const title = t('LLM 비용 진단 · CTO 브리프', 'LLM cost scan · CTO brief');
    const rows = Object.entries(labels()).map(([k, label]) => `| ${label} | ${money(result[k])} | ${won(result.krw[k])} |`);
    return [`# TokenLeak PATROLL — ${title}`, '', source() + ' · $1 = ' + won(fx), '',
      `| ${t('항목', 'Metric')} | USD | KRW |`, '| --- | ---: | ---: |', ...rows, '',
      `**${t('절감률', 'Reduction')} ${pct(result.percent)}**`, '',
      ...metrics().map(([k, v]) => `- ${k} — ${v}`), '',
      '## ' + t('월 절감액 순 개선안', 'Changes by monthly savings'), '',
      ...entries().map(({ name, value, drop, difficulty, detail, path }) =>
        `- **${name}** — ${money(value)} (${drop}) · ${t('난이도', 'Effort')} ${difficulty}\n  ${value ? detail : t('추가 절감액 미산정', 'No incremental savings projected')}${audited() ? ' — ' + path : ''}`),
      '', '## ' + t('추정 기준', 'Assumptions'), '', methodology(),
      result.stats.models.map(id => RATES[id].name).join(' · '), ...caveats(),
      ...(audited() ? [t('패치 10개 파일 · +250 / −51 LOC · 테스트 8/8 통과 · 자정 날짜 버그 수정', '10 files · +250 / −51 LOC · 8/8 tests passed · Midnight date bug fixed')] : []),
      '', '## ' + t('48시간 무료 PR 진단', 'Free 48-hour PR audit'), '',
      t('평가 통과 시 예상 성공보수', 'Est. fee if all gates pass') + ' ' + fees().domestic + ' + VAT / ' + fees().international + ' · ' + terms(), '', disclaimer(),
      '', '와이엘디에이치 (488-13-02187) · developer.ohead@gmail.com'].join('\n');
  }

  function toast(message) {
    clearTimeout(timer);
    $('.toast').hidden = false;
    $('.toast').textContent = message;
    timer = setTimeout(() => { $('.toast').hidden = true; }, 3500);
  }
  function modal(title, html) {
    $('#dialog-title').textContent = title;
    $('#dialog-body').innerHTML = html;
    $('#dialog').showModal();
  }
  async function copy(text) {
    try {
      await navigator.clipboard.writeText(text);
      toast(t('클립보드에 복사했습니다.', 'Copied to clipboard.'));
    } catch {
      modal(t('텍스트를 직접 복사하세요', 'Select and copy the text'), '<textarea rows="10" readonly aria-labelledby="dialog-title"></textarea>');
      const field = $('#dialog textarea');
      field.value = text;
      field.select();
    }
  }
  $('#close-dialog').onclick = () => $('#dialog').close();
  $('#dialog').onclose = () => $('#dialog-body').replaceChildren();
  $('#fx').onclick = () => {
    modal(t('환율 설정', 'Exchange rate'), `<form method="dialog"><label>1 USD = KRW
      <input type="number" inputmode="decimal" value="${fx}" step="0.01" min="0.01" max="1000000" required></label>
      <button class="btn primary">${t('적용', 'Apply')}</button></form>`);
    $('#dialog form').onsubmit = event => {
      event.preventDefault();
      fx = $('#dialog input').valueAsNumber;
      $('#dialog').close();
      compute();
    };
    $('#dialog input').focus();
  };
  all('.help').forEach(b => b.onclick = () => {
    modal(t('CSV 형식 안내', 'CSV format guide'), `
      <p>${t('UTF-8로 저장한 한 달치 CSV를 사용하세요. 파일은 이 브라우저에서만 처리합니다. 쉼표, 탭, 세미콜론 구분자를 지원합니다.',
        'Use one month of UTF-8 CSV. Files stay in this browser. Comma, tab and semicolon delimiters work.')}</p>
      <p>${t('USD 비용이 있으면 우선 적용합니다. 비용만 있는 행은 절감액에서 제외합니다. 사용량으로 계산하려면 모델과 토큰 수가 필요합니다.',
        'Billed USD takes priority. Cost-only rows count toward spend only. Token pricing requires a model and token counts.')}</p>
      <code>model, input_tokens, cached_input_tokens, output_tokens, requests, cost_usd</code>
      <p><b>OpenAI</b> · ${t('입력에 캐시 적중분이 포함됩니다.', 'Input includes cache hits.')}</p>
      <code>prompt_tokens / n_context_tokens_total · input_cached_tokens · completion_tokens / n_generated_tokens_total · num_model_requests · cost</code>
      <p><b>Anthropic</b> · ${t('일반 입력과 캐시 읽기·쓰기를 따로 합산합니다.', 'Uncached, read and write tokens are additive.')}</p>
      <code>uncached_input_tokens / input_tokens · cache_read_input_tokens · cache_creation_input_tokens · output_tokens</code>
      <p>${t('절감 분석 모델', 'Savings models')} · ${models.map(id => RATES[id].name).join(', ')}</p>
      <div class="downloads">${Object.entries(sampleNames).map(([key,name]) => `<a download href="./sample_${key}_usage.csv">${icon('down')}${name} CSV</a>`).join('')}</div>`);
  });
  $('#brief').onclick = () => copy(brief());
  $('#print').onclick = () => window.print();
  $('#report').onclick = event => {
    const step = event.target.closest('[data-step]');
    if (step) selectStep(step.dataset.step);
  };

  function cancelRead() {
    job++;
    worker?.terminate();
    worker = null;
    busy = false;
  }
  function finishRead(id, name, payload) {
    if (id !== job) return;
    cancelRead();
    if (payload.data) {
      data = payload.data;
      sample = name;
      selected = null;
      Object.assign(assumptions, ASSUMPTIONS);
      $('#assumptions .fields').innerHTML = fields(assumptions);
      compute();
      toast(t('분석 완료 · 월 절감액 ', 'Scan complete · Monthly savings ') + money(result.savings));
    } else {
      // Keep the prior scan available with its original source and distinguish
      // it from the rejected file. Avoid exporting invalid inputs as a new scan.
      status(new ScanError(payload.error, payload.row));
    }
    updateUpload();
  }
  async function load(file, name = '') {
    cancelRead();
    const id = job;
    busy = true;
    status(null);
    updateUpload();
    try {
      if (name) {
        const response = await fetch(`./sample_${name}_usage.csv`, { mode: 'same-origin' });
        if (!response.ok) throw new ScanError('file');
        file = await response.blob();
      }
      if (id !== job) return;
      if (file.size > MAX_BYTES) throw new ScanError('size');
      const parseHere = async () => {
        try {
          const contents = await file.text();
          if (id === job) finishRead(id, name, { data: parseCSV(contents) });
        } catch (e) { finishRead(id, name, { error: e.code || 'file', row: e.row }); }
      };
      if (file.size < 256 * 1024 || !window.Worker) return parseHere();
      try {
        worker = new Worker(new URL('./app.js', import.meta.url), { type: 'module' });
        worker.onmessage = e => finishRead(id, name, e.data);
        worker.onerror = () => { if (id === job) parseHere(); };
        worker.postMessage(file);
      } catch {
        // Browsers without module worker support still parse locally.
        return parseHere();
      }
    } catch (e) { finishRead(id, name, { error: e.code || 'file', row: e.row }); }
  }
  $('#clear').onclick = () => {
    cancelRead();
    data = null;
    sample = '';
    selected = null;
    $('#assumptions').open = false;
    updateUpload();
    compute();
    $('#drop').focus();
  };
  $('#drop').onclick = () => $('#file').click();
  $('#file').onchange = event => {
    if (event.target.files[0]) load(event.target.files[0]);
    event.target.value = '';
  };
  for (const type of ['dragover', 'drop']) document.addEventListener(type, e => {
    if (e.dataTransfer.types.includes('Files')) e.preventDefault();
  });
  $('#drop').ondragover = () => $('#drop').classList.add('dragging');
  $('#drop').ondragleave = () => $('#drop').classList.remove('dragging');
  $('#drop').ondrop = e => {
    e.preventDefault();
    $('#drop').classList.remove('dragging');
    if (e.dataTransfer.files[0]) load(e.dataTransfer.files[0]);
  };
  all('[data-sample]').forEach(b => b.onclick = () => load(null, b.dataset.sample));
  function switchTab(next) {
    cancelRead();
    tab = next;
    selected = null;
    all('[role=tab]').forEach(b => {
      const active = b.getAttribute('aria-controls') === tab;
      b.setAttribute('aria-selected', active);
      b.tabIndex = active ? 0 : -1;
      $('#' + b.getAttribute('aria-controls')).hidden = !active;
    });
    updateUpload();
    compute();
  }
  const tabs = all('[role=tab]');
  tabs.forEach((button, i) => {
    button.onclick = () => switchTab(button.getAttribute('aria-controls'));
    button.onkeydown = e => {
      const next = { ArrowLeft: (i + 2) % 3, ArrowRight: (i + 1) % 3, Home: 0, End: 2 }[e.key];
      if (next === undefined) return;
      e.preventDefault();
      tabs[next].focus();
      tabs[next].click();
    };
  });
  $('#case').onclick = e => {
    if (!e.target.closest('#load-audit')) return;
    auditModel = AUDIT.model;
    $('#audit select').value = auditModel;
    switchTab('audit');
    $('#tab-audit').focus({ preventScroll: true });
    $('#scanner').scrollIntoView();
  };
  $('#scanner').oninput = event => {
    const el = event.target;
    if (!el.name) return;
    if (tab === 'audit') auditModel = el.value;
    else {
      const state = imported() ? assumptions : quick;
      state[el.name] = el.name === 'model' ? el.value : el.name === 'docs' && !el.value ? 0 : el.valueAsNumber;
      if (el.name === 'docs') {
        const searches = $('#quick input[name=searches]');
        searches.parentElement.hidden = quick.docs <= 1;
        if (quick.docs <= 1 && !searches.validity.valid) {
          quick.searches = 50000;
          searches.value = quick.searches;
        }
      }
    }
    selected = null;
    compute();
  };

  const form = $('#intake');
  const subject = () => t('TokenLeak · 48시간 무료 진단 신청', 'TokenLeak · Free 48-hour audit request');
  const mode = form.elements.namedItem('mode');
  function updateMode() {
    $('#mode-detail').textContent = mode.selectedOptions[0].textContent;
  }
  mode.onchange = updateMode;
  mode.oninput = updateMode;
  function packet(format) {
    const fields = form.querySelectorAll('input,select,textarea');
    for (const field of fields) {
      if (!field.validity.valid || (field.required && !field.value.trim())) {
        $('#form-error').hidden = false;
        $('#form-error').textContent = t('필수 항목과 이메일 형식을 확인하세요.', 'Check the required fields and email format.');
        field.setAttribute('aria-invalid', 'true');
        field.focus();
        return;
      }
    }
    $('#form-error').hidden = true;
    const draft = intakeDraft(subject(), fields);
    if (format === 'email') {
      window.location.href = draft.email;
      toast(t('메일 앱이 열리지 않으면 텍스트를 복사해 주세요.', 'If no mail app opens, use Copy text.'));
    } else copy(draft[format]);
  }
  form.onsubmit = e => { e.preventDefault(); packet('email'); };
  form.oninput = e => { e.target.removeAttribute('aria-invalid'); $('#form-error').hidden = true; };
  $('#json').onclick = () => packet('json');
  $('#text').onclick = () => packet('text');
  const localized = all('[data-en]').map(el => [el, el.textContent]);
  const description = $('meta[name=description]');
  const descriptionKo = description.content;
  function language(next) {
    lang = next;
    document.documentElement.lang = lang;
    document.title = 'TokenLeak PATROLL — ' + t('LLM 비용 진단 · 파레토 검증 · CI 가드', 'LLM cost scanner, Pareto evals and CI Guard');
    description.content = t(descriptionKo, 'Scan OpenAI and Claude CSVs locally. Compare costs and quality on 200 traces and get a tested patch without granting repository access.');
    localized.forEach(([el, ko]) => { el.textContent = t(ko, el.dataset.en); });
    all('[data-lang]').forEach(b => b.setAttribute('aria-pressed', b.dataset.lang === lang));
    all('h1').forEach(h => { h.hidden = h.lang !== lang; });
    $('#close-dialog').setAttribute('aria-label', t('닫기', 'Close'));
    $('#print').title = t('인쇄 또는 PDF로 저장', 'Print or save as PDF');
    $('#form-error').hidden = true;
    $('.toast').hidden = true;
    const previous = error;
    renderInputs();
    renderCase();
    renderStrategy();
    updateMode();
    updateUpload();
    compute();
    if (previous && tab === 'upload') status(previous);
  }
  all('[data-lang]').forEach(b => b.onclick = () => language(b.dataset.lang));
  language('ko');
  $('#startup').remove();
}
