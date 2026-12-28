import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import {
  RATES, FX, AUDIT, ScanError, analyzeCSV, parseCSV, benchmark, estimate, pilotFee
} from './engine.js';

const read = file => readFileSync(new URL(file, import.meta.url), 'utf8');
const near = (actual, expected) => assert.ok(Math.abs(actual - expected) <= 1e-8 * Math.max(1, Math.abs(expected)), `${actual} ≠ ${expected}`);
const rejects = (fn, code) => assert.throws(fn, e => e instanceof ScanError && e.code === code);
function consistent(r) {
  assert.ok(r.optimized >= 0 && r.optimized <= r.current);
  assert.ok(r.percent >= 0 && r.percent <= 100);
  for (const value of Object.values(r.breakdown)) assert.ok(Number.isFinite(value) && value >= 0);
  near(r.current, r.optimized + r.savings);
  near(Object.values(r.breakdown).reduce((a, b) => a + b), r.savings);
  near(r.annual, r.savings * 12);
  assert.equal(r.krw.savings, Math.round(r.savings * r.fx));
  assert.equal(r.fee, r.percent < 15 ? 0 : Math.min(1e4, r.savings));
}

// Published report figures, including the conservative pre-cached scenario.
for (const [id, cache, before, after, saved, percent, year] of [
  ['claude-sonnet-5-5', 0, 2676.60, 661.83, 2014.77, 75.3, 24177],
  ['claude-sonnet-4-6', 0, 4014.90, 1077.93, 2936.97, 73.2, 35244],
  ['gpt-4o', 0, 3298.25, 1370.47, 1927.78, 58.4, 23133],
  ['gpt-4o', 50, 2772.44, 1370.47, 1401.97, 50.6, 16824]
]) {
  test(`mem0 @ 01e7109 · ${id} · ${cache}% pre-cached`, () => {
    const r = benchmark(id, FX, cache);
    consistent(r);
    assert.deepEqual([r.current, r.optimized, r.savings].map(n => +n.toFixed(2)), [before, after, saved]);
    assert.equal(+r.percent.toFixed(1), percent);
    assert.equal(Math.round(r.annual), year);
    assert.equal(r.stats.requests, 1100000);
    assert.equal(r.stats.tokens, 1243300000);
    assert.equal(Object.keys(r.breakdown).length, 4);
  });
}
test('raw benchmark precision and individual changes', () => {
  const r = benchmark();
  near(r.optimized, 661.8315);
  near(r.breakdown.caching, 1396.558);
  near(r.breakdown.batching, 470.2);
  near(r.breakdown.skip, 139.0105);
  near(r.breakdown.compact, 9);
  assert.equal(r.fx, 1420);
  assert.equal(r.krw.savings, 2860971);
  assert.equal(benchmark(undefined, 1300).krw.annual, Math.round(1300 * 24177.222));
});
test('pilot fee boundary and cap', () => {
  assert.equal(pilotFee(200, 14.99999), 0);
  assert.equal(pilotFee(200, 15), 200);
  assert.equal(pilotFee(25000, 80), 10000);
});
for (const [model, input, output, read, write, altIn, altOut] of [
  ['claude-sonnet-5-5', 2, 10, .1, 2.5, .1, .5],
  ['claude-sonnet-4-6', 3, 15, .3, 3.75, .8, 4],
  ['gpt-4o', 2.5, 10, 1.25, 2.5, .15, .6],
  ['gpt-4.1', 2, 8, .5, 2, .4, 1.6]
]) {
  test(`${model} · pricing, routing and caching`, () => {
    const options = { ...AUDIT, model, calls: 1000, system: 1000, context: 0, output: 1000, phatic: 0, docs: 0 };
    const initial = estimate(options);
    near(initial.current, input + output);
    near(initial.optimized, .9 * read + .1 * write + output);
    const routed = estimate({ ...options, cache: 50, routing: 100 });
    near(routed.current, .5 * (read + write) + output);
    near(routed.optimized, altIn + altOut);
    consistent(routed);
    for (const phatic of [0, 10, 100]) for (const routing of [0, 100]) for (const cache of [0, 95, 100]) {
      consistent(estimate({ ...options, phatic, routing, cache, docs: 25 }));
    }
  });
}
test('no double counting when skipping every turn or using a hot cache', () => {
  const r = estimate({ ...AUDIT, cache: 100, routing: 85, phatic: 100, docs: 0 });
  near(r.optimized, 0);
  for (const key of ['batching', 'compact', 'routing', 'caching']) near(r.breakdown[key], 0);
  consistent(r);
});
test('input constraints', () => {
  for (const fields of [{ calls: 0 }, { cache: NaN }, { routing: 101 }, { docs: 1.5 }, { context: -10 }, { phatic: Infinity }]) {
    rejects(() => estimate({ ...AUDIT, ...fields }), 'range');
  }
  rejects(() => estimate({ ...AUDIT, model: 'unknown' }), 'model');
  rejects(() => estimate({ ...AUDIT, system: 0, context: 0, output: 0 }), 'emptyTokens');
  rejects(() => benchmark(AUDIT.model, 0), 'range');
});
test('OpenAI cached input is a subset, dated versions and all requested aliases', () => {
  for (const [input, reads, output, requests] of [
    ['input_tokens', 'cached_input_tokens', 'output_tokens', 'requests'],
    ['prompt_tokens', 'input_cached_tokens', 'completion_tokens', 'num_model_requests'],
    ['n_context_tokens_total', 'cache_read_input_tokens', 'n_generated_tokens_total', 'requests']
  ]) {
    const r = analyzeCSV(`model,${input},${reads},${output},${requests}\ngpt-4o-2024-08-06,1000000,400000,100000,130`);
    assert.equal(r.stats.reads, 400000);
    assert.equal(r.stats.tokens, 1000000);
    assert.equal(r.stats.requests, 130);
    near(r.current, 3);
    consistent(r);
  }
});
test('Anthropic input is additive, cache writes charged once', () => {
  for (const input of ['input_tokens', 'uncached_input_tokens']) {
    const r = analyzeCSV(`model,${input},cache_read_input_tokens,cache_creation_input_tokens,output_tokens\nclaude-sonnet-4-6-20260217,1000000,500000,300000,100000`);
    assert.equal(r.stats.tokens, 1800000);
    near(r.current, 3 + .15 + 1.125 + 1.5);
    consistent(r);
  }
});
test('quotes, escaped quotes, UTF-8 BOM, CRLF, empty lines and thousands', () => {
  const csv = '\uFEFF"Model","Input Tokens","Notes","Cost (USD)"\r\n\r\n"GPT-4.1","1,000","a, ""quote""\r\nsecond line","$1,200.50"\r\n';
  const data = parseCSV(csv);
  assert.equal(data.count, 1);
  assert.equal(data.explicit, 1);
  assert.ok(!JSON.stringify(data).includes('quote'));
  const r = analyzeCSV(data);
  near(r.current, 1200.5);
  assert.equal(r.stats.tokens, 1000);
  consistent(r);
});
test('mixed billing and token-only rows, unknown costs and small-model share', () => {
  const r = analyzeCSV('sep=;\nmodel;input_tokens;cost\nGPT-4o;1000000;20\nclaude-sonnet-5-5;1000000;\nother;0;5\ngpt-4o-mini;1000000;');
  near(r.current, 27.15);
  near(r.stats.frontier, 22);
  near(r.stats.eligible, 6.6);
  near(r.stats.unmodeled, 5.15);
  assert.equal(r.stats.explicit, 2);
  consistent(r);
});
test('cost-only billing CSV and free rows never invent token savings', () => {
  const cost = analyzeCSV('amount.value\tamount.currency\n1.99\tusd\n3.51\tUSD');
  near(cost.current, 5.50);
  assert.equal(cost.savings, 0);
  near(analyzeCSV('amount_usd_cents\n374').current, 3.74);
  const free = analyzeCSV('model,input_tokens,cost_usd\ngpt-4o,2500000,0');
  assert.equal(free.current, 0);
  assert.equal(free.percent, 0);
  consistent(free);
});
test('file assumptions are adjustable and do not mutate parsed data', () => {
  const data = parseCSV('model,input_tokens\ngpt-4.1,1000000');
  const r = analyzeCSV(data, { systemShare: 0, routing: 0, phatic: 0 });
  near(r.savings, .2);
  near(r.breakdown.compact, .2);
  assert.ok(analyzeCSV(data).savings > r.savings);
  rejects(() => analyzeCSV(data, { phatic: -1 }), 'range');
});
test('reject broken or ambiguous imports with actionable error codes', () => {
  for (const [csv, code] of [
    ['', 'empty'], ['model,cost', 'empty'], ['blah,notes\n1,2', 'headers'],
    ['cost,cost\n2,2', 'headers'], ['model,cost\ngpt-4o', 'width'],
    ['model,cost\ngpt-4o,"2', 'syntax'], ['cost\n-1', 'numeric'],
    ['model,output_tokens\ngpt-4o,1.5', 'numeric'], ['cost,currency\n1,EUR', 'currency'],
    ['model,input_tokens\nunsupported,100', 'model'], ['cost\n4\0', 'encoding'],
    ['model,input_tokens,cached_input_tokens\ngpt-4o,1,2', 'cache'],
    ['model,input_tokens,cached_input_tokens\ngpt-4o-mini,10,2', 'pricing']
  ]) rejects(() => parseCSV(csv), code);
});
for (const [provider, current, requests, tokens, reads, pct] of [
  ['openai', 2301.557, 262020, 968700000, 122920000, 46.9],
  ['anthropic', 2728.949, 193200, 1096040000, 98740000, 54.2]
]) {
  test(`sample ${provider} · full month`, () => {
    const csv = read(`sample_${provider}_usage.csv`);
    const result = analyzeCSV(csv);
    consistent(result);
    near(result.current, current);
    assert.equal(result.stats.count, 9);
    assert.equal(result.stats.requests, requests);
    assert.equal(result.stats.tokens, tokens);
    assert.equal(result.stats.reads, reads);
    assert.equal(+result.percent.toFixed(1), pct);
    assert.ok(result.stats.models.every(id => Object.hasOwn(RATES, id)));
  });
}
test('split cache-write buckets, human-readable labels and inclusive totals', () => {
  const r = analyzeCSV('Model,Input Tokens (Uncached),Input Tokens (Cache Read),Input Tokens (Cache Write 5m),Input Tokens (Cache Write 1h)\nClaude Sonnet 5.5,1000000,500000,200000,300000');
  const t = analyzeCSV('model,total_input_tokens,cache_creation_input_tokens,cache_read_input_tokens\nclaude-sonnet-5-5,2000000,500000,500000');
  near(r.current, 3.3);
  near(t.current, 3.3);
  assert.equal(t.stats.tokens, r.stats.tokens);
  consistent(r);
});
test('large browser worker path returns aggregates only and reports invalid rows', async () => {
  const messages = [];
  globalThis.self = { postMessage: payload => messages.push(payload) };
  try {
    await import('./app.js');
    const large = new Blob(['model,cost,project\n', 'gpt-4o,1.25,internal-identifier\n'.repeat(18000)]);
    await self.onmessage({ data: large });
    const parsed = messages[0].data;
    assert.equal(parsed.count, 18000);
    near(analyzeCSV(parsed).current, 22500);
    assert.ok(!JSON.stringify(parsed).includes('internal-identifier'));
    await self.onmessage({ data: new Blob(['model,cost\ngpt-4o,NaN']) });
    assert.deepEqual(messages[1], { error: 'numeric', row: 2 });
  } finally { delete globalThis.self; }
});
test('footer uses only the approved business identity and email', () => {
  const footer = read('index.html').match(/<footer[^>]*>(.*?)<\/footer>/s)[1];
  assert.equal(footer.replace(/<[^>]+>/g, ''), '와이엘디에이치 (488-13-02187) · developer.ohead@gmail.com');
});

// Keep browser-facing checks dependency-free for the same static-site workflow.
const html = read('index.html');
const ui = read('app.js');
const tags = (source, pattern) => Array.from(source.matchAll(pattern), match => match[1]);

test('unique IDs, navigation targets, SVG references and accessible controls resolve', () => {
  const ids = tags(html + ui, /\sid="([^"$]+)"/g);
  assert.equal(ids.length, new Set(ids).size);
  const targets = [
    ...tags(html + ui, /href="#([\w-]+)"/g),
    ...tags(html, /url\(#([\w-]+)\)/g),
    ...tags(html + ui, /aria-(?:controls|labelledby|describedby)="([\w-]+)"/g),
    ...tags(ui, /icon\('([\w-]+)'\)/g)
  ];
  for (const id of targets) assert.ok(ids.includes(id), 'Missing #' + id);
  assert.deepEqual(tags(html.match(/<nav>(.*?)<\/nav>/s)[1], /href="#(.*?)"/g),
    ['scanner', 'how', 'pareto', 'pricing', 'case']);
  assert.ok(ids.includes('pilot') && ids.includes('faq') && ids.includes('results'));
  assert.equal(tags(html, /href="(\.\/pareto-report\.html)"/g).length, 2);
  for (const title of tags(html, /<h1 [^>]*>(.*?)<\/h1>/g)) assert.match(title, / <br> /);
});

test('strict CSP and local-only application assets', () => {
  const csp = html.match(/http-equiv="Content-Security-Policy" content="([^"]+)"/)[1].split('; ');
  for (const directive of ["default-src 'none'", "connect-src 'self'", "script-src 'self'",
    "style-src 'self'", "worker-src 'self'", "form-action 'none'", "base-uri 'none'"]) {
    assert.ok(csp.includes(directive), directive);
  }
  assert.doesNotMatch(html + ui, /unsafe-inline|unsafe-eval|\s(?:style|on\w+)="|<script[^>]*>\s*[^<\s]/i);
  assert.doesNotMatch(html, /<(?:link|script|img|iframe|source)\b[^>]+(?:src|href)="(?:https?:)?\/\//i);
  assert.doesNotMatch(read('styles.css'), /@import|@font-face|url\(/i);
  assert.doesNotMatch(ui, /localStorage|sessionStorage|sendBeacon/);
});

test('case study links point to the patch, upstream issue and draft PR', () => {
  for (const url of ['mem0ai/mem0/pull/8485','mem0ai/mem0/issues/8484','tokenleak-patroll/tokenleak-patroll.github.io']) {
    assert.ok(ui.includes('href="https://github.com/' + url + '"'));
  }
  assert.ok(ui.includes('49/49 pytest passed'));
});

test('sample preview ties each strategy to its quality, CPK savings and four gates', async () => {
  const { DEMO_CPK, STRATEGIES, evaluateStrategy } = await import('./app.js?service');
  const keys = tags(html, /data-strategy="(\w+)"/g);
  assert.deepEqual(keys, Object.keys(STRATEGIES));
  assert.deepEqual(keys.map(k => STRATEGIES[k].quality), [100.0, 99.4, 98.6]);
  let lastCost = DEMO_CPK;
  for (const key of keys) {
    const recipe = STRATEGIES[key];
    const { savings, passed, gates } = evaluateStrategy(recipe);
    assert.ok(passed && Object.keys(gates).length === 4);
    assert.ok(recipe.cpk > 0 && recipe.cpk < lastCost);
    near(DEMO_CPK * (1 - savings / 100), recipe.cpk);
    const qLabel = recipe.quality.toFixed(1);
    assert.ok(html.includes('품질 ' + qLabel + '%') && html.includes('Quality ' + qLabel + '%'));
    lastCost = recipe.cpk;
  }
});

test('each evaluation gate independently vetoes a candidate, including the 91.2% swap', async () => {
  const { DEMO_CPK, evaluateStrategy } = await import('./app.js?service');
  const edge = { schema: 99.5, quality: 98, p95: 10, cpk: DEMO_CPK * .85 };
  assert.equal(evaluateStrategy(edge).passed, true);
  for (const [gate, change] of [
    ['quality', { quality: 91.2 }], ['schema', { schema: 99.49 }],
    ['latency', { p95: 10.01 }], ['cost', { cpk: edge.cpk + .01 }]
  ]) {
    const { gates, passed } = evaluateStrategy({ ...edge, ...change });
    assert.equal(passed, false);
    assert.equal(gates[gate], false);
    assert.equal(Object.values(gates).filter(Boolean).length, 3);
  }
});

test('Guard includes three line-specific examples and a five-line Action snippet', () => {
  for (const code of ['TL001', 'TL002', 'TL004']) {
    const finding = html.split('<code>' + code + '</code>')[1].split('</li>')[0];
    assert.match(finding, /\.(py|ts):\d+/);
    assert.match(finding, /\+\$\d+/);
  }
  const yaml = html.match(/<code id="guard-yaml">([\s\S]+?)<\/code>/)[1].replace(/<[^>]+>/g,'');
  assert.equal(yaml.split('\n').length, 5);
  assert.match(yaml, /tokenleak_guard@/);
  assert.match(yaml, /fail-on: high/);
});

test('all three intake modes survive KR and EN text, JSON and encoded email drafts', async () => {
  const { intakeDraft } = await import('./app.js?service');
  const options = html.match(/<select name="mode"[^>]*>(.*?)<\/select>/s)[1];
  const modes = [...options.matchAll(/<option value="(\w+)" data-en="([^"]+)">([^<]+)/g)];
  assert.deepEqual(modes.map(m => m[1]), ['csv', 'patch', 'pr']);
  for (const [,value,en,ko] of modes) for (const textContent of [en,ko]) {
    const label = textContent === ko ? '진행 방식 선택' : 'Engagement mode';
    const labels = [{ querySelector: () => ({ textContent: label }) }];
    const subject = 'TokenLeak · A & B';
    const draft = intakeDraft(subject, [
      { name: 'mode', value, selectedOptions: [{ textContent }], labels },
      { name: 'notes', value: ' Markdown & #tags + 10% ', labels }
    ]);
    assert.equal(JSON.parse(draft.json).mode, textContent);
    assert.ok(draft.text.includes(label + ' — ' + textContent));
    const mail = new URL(draft.email);
    assert.equal(mail.pathname, 'developer.ohead@gmail.com');
    assert.equal(mail.searchParams.get('subject'), subject);
    assert.equal(mail.searchParams.get('body'), draft.text);
    assert.ok(draft.text.endsWith('Markdown & #tags + 10%'));
  }
});

test('native FAQ and service copy are bilingual', () => {
  const faq = html.match(/<section id="faq"[^>]*>(.*?)<\/section>/s)[1];
  assert.equal(tags(faq, /<details>\s*<summary data-en="([^"]+)">/g).length, 5);
  assert.equal(tags(faq, /<p data-en="([^"]+)">/g).length, 5);
  for (const section of ['how', 'pareto', 'pricing', 'faq', 'pilot']) {
    const content = html.split('id="' + section + '"')[1].split('</section>')[0];
    for (const [,attrs,copy] of content.matchAll(/<\w+([^>]*)>([^<>]*[가-힣][^<>]*)</g)) {
      assert.match(attrs, /data-en="[^"]+"/, copy);
    }
  }
});
