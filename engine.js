// USD per million tokens. Cache prices are multiples of the input rate.
// These are the fixed rates of the audit, independent of live price changes.
export const RATES = Object.freeze({
  'claude-sonnet-5-5': { name: 'Claude Sonnet 5.5', in: 2, out: 10, cacheRead: .05, cacheWrite: 1.25, cheapAlt: 'claude-haiku-5-5' },
  'claude-sonnet-4-6': { name: 'Claude Sonnet 4.6', in: 3, out: 15, cacheRead: .1, cacheWrite: 1.25, cheapAlt: 'claude-haiku-4-5' },
  'gpt-4o': { name: 'OpenAI GPT-4o', in: 2.5, out: 10, cacheRead: .5, cacheWrite: 1, cheapAlt: 'gpt-4o-mini' },
  'gpt-4.1': { name: 'OpenAI GPT-4.1', in: 2, out: 8, cacheRead: .25, cacheWrite: 1, cheapAlt: 'gpt-4.1-mini' },
  'claude-haiku-5-5': { name: 'Claude Haiku 5.5', in: .10, out: .50 },
  'claude-haiku-4-5': { name: 'Claude Haiku 4.5', in: .80, out: 4 },
  'gpt-4o-mini': { name: 'OpenAI GPT-4o mini', in: .15, out: .60 },
  'gpt-4.1-mini': { name: 'OpenAI GPT-4.1 mini', in: .4, out: 1.60 }
});
for (const rate of Object.values(RATES)) Object.freeze(rate);

export const FX = 1420;
export const MAX_BYTES = 20 * 1024 ** 2;
export const ASSUMPTIONS = Object.freeze({ systemShare: 50, routing: 30, phatic: 10 });
export const AUDIT = Object.freeze({
  model: 'claude-sonnet-5-5', calls: 100000, system: 8413, context: 650,
  output: 140, cache: 0, routing: 0, phatic: 25, docs: 20, searches: 50000
});
const MILLION = 1e6;
const empty = () => ({ caching: 0, skip: 0, compact: 0, routing: 0, batching: 0 });

export class ScanError extends Error {
  constructor(code, row = 0) {
    super(code);
    this.code = code;
    this.row = row;
  }
}
function check(value, max, min = 0, integer = false) {
  if (!Number.isFinite(value) || value < min || value > max || (integer && !Number.isInteger(value))) {
    throw new ScanError('range');
  }
}

export function pilotFee(savings, percent) {
  return percent < 15 ? 0 : Math.min(10000, savings);
}

function summarize(current, breakdown, stats, fx) {
  check(fx, 1000000, .01);
  const savings = Math.min(current, Object.values(breakdown).reduce((a, b) => a + b, 0));
  const percent = current ? 100 * savings / current : 0;
  const usd = { current, optimized: current - savings, savings, annual: savings * 12, fee: pilotFee(savings, percent) };
  const krw = Object.fromEntries(Object.entries(usd).map(([k, v]) => [k, Math.round(v * fx)]));
  return { ...usd, krw, fx, percent, breakdown, stats };
}

// Quantities are aggregate tokens. Each step consumes only the remaining cost.
// Price reductions are clipped at zero: a more expensive change is never applied.
function project(rate, { system, context, output, reads, writes, routing, phatic, trimmed = context * .10 }) {
  const changes = empty();
  const inputPrice = rate.in / MILLION;
  const outputCost = output * rate.out / MILLION;
  const prefix = inputPrice * (system - reads - writes + reads * rate.cacheRead + writes * rate.cacheWrite);
  const current = prefix + context * inputPrice + outputCost;
  const target = system * inputPrice * (.9 * rate.cacheRead + .1 * rate.cacheWrite);
  changes.caching = Math.max(0, prefix - target);
  const cachedCost = current - changes.caching;
  changes.skip = phatic / 100 * cachedCost;
  const kept = 1 - phatic / 100;
  changes.compact = trimmed * inputPrice * kept;
  const alt = RATES[rate.cheapAlt];
  // Compare against list price on the smaller model, with no assumed cache hits.
  const cheap = ((system + context - trimmed) * alt.in + output * alt.out) / MILLION;
  changes.routing = Math.max(0, (cachedCost - trimmed * inputPrice - cheap) * kept * routing / 100);
  return { current, changes };
}

function calculate({ model, calls, system, context, output, cache, routing, phatic,
  docs = 0, searches = Math.round(calls / 2) }, fx, audit) {
  const rate = RATES[model];
  if (!rate?.cheapAlt) throw new ScanError('model');
  check(calls, 1e10, 1, true);
  check(searches, 1e10, 0, true);
  check(docs, 1000, 0, true);
  for (const value of [cache, routing, phatic]) check(value, 100);
  for (const value of [system, context, output]) check(value, 1e7);
  if (!system && !context && !output) throw new ScanError('emptyTokens');
  const reads = calls * system * cache / 100;
  const { current, changes } = project(rate, {
    system: calls * system, context: calls * context, output: calls * output, reads,
    writes: cache > 0 ? calls * system - reads : 0, routing, phatic, trimmed: audit ? calls * 60 : undefined
  });
  let before = 0, rerankInput = 0, extraRequests = 0;
  if (docs > 1 && searches) {
    // verify_and_benchmark.py: 142 system + 150 query + 45 document tokens.
    // Each group of up to 20 documents pays a new shared 88 + 150 prefix.
    extraRequests = searches * docs;
    rerankInput = extraRequests * 337;
    before = (rerankInput * rate.in + extraRequests * 5 * rate.out) / MILLION;
    const batchedInput = searches * (Math.ceil(docs / 20) * 238 + docs * 55);
    const after = (batchedInput * rate.in + extraRequests * 12 * rate.out) / MILLION;
    changes.batching = Math.max(0, before - after);
  }
  if (audit) delete changes.routing;
  const total = current + before;
  return summarize(total, changes, {
    requests: calls + extraRequests, tokens: calls * (system + context) + rerankInput, reads,
    frontier: total, eligible: current * routing / 100, models: [model], unmodeled: 0
  }, fx);
}

export function estimate(options, fx = FX) {
  return calculate(options, fx, false);
}

export function benchmark(model = AUDIT.model, fx = FX, cache = 0) {
  if (!['claude-sonnet-5-5', 'claude-sonnet-4-6', 'gpt-4o'].includes(model)) throw new ScanError('model');
  // The patch removes exactly 60 tokens per active turn (650 -> 590).
  return calculate({ ...AUDIT, model, cache }, fx, true);
}

// CSV reader: quoted delimiters, escaped quotes, embedded newlines, CR/LF,
// UTF-8 BOM, Excel delimiter declarations and alternate delimiters.
function* records(source) {
  if (typeof source !== 'string' || !source.trim()) throw new ScanError('empty');
  if (source.length > MAX_BYTES) throw new ScanError('size');
  if (source.includes('\0') || source.includes('\uFFFD')) throw new ScanError('encoding');
  const data = source.trimStart();
  const directive = /^sep=([,;\t])\r?\n/i.exec(data);
  let start = directive?.[0].length ?? 0;
  const firstLine = data.slice(start).split(/[\r\n]/, 1)[0].replace(/"(?:[^"]|"")*"/g, '');
  const delimiter = directive?.[1] ?? firstLine.match(/[,;\t]/)?.[0] ?? ',';
  let line = 1, row = [], value = '', quoted = false, closed = false;
  for (let i = start; i <= data.length; i++) {
    const c = data[i];
    if (quoted) {
      if (c === '"' && data[i + 1] === '"') { value += '"'; i++; }
      else if (c === '"') { quoted = false; closed = true; }
      else if (c === undefined) throw new ScanError('syntax', line);
      else value += c;
    } else if (c === delimiter || c === '\r' || c === '\n' || c === undefined) {
      row.push(value.trim());
      if (row.length > 1024) throw new ScanError('headers', line);
      value = '';
      closed = false;
      if (c !== delimiter) {
        if (row.some(Boolean)) yield { row, line };
        if (c === '\r' && data[i + 1] === '\n') i++;
        row = [];
        line++;
      }
    } else if (c === '"' && !closed && !value.trim()) {
      quoted = true;
      value = '';
    } else if (closed ? !/\s/.test(c) : c === '"') {
      throw new ScanError('syntax', line);
    } else value += c;
    if (value.length > 1e6) throw new ScanError('size', line);
  }
}

const aliases = {
  model: ['model', 'model_id', 'model_name', 'model_version', 'snapshot_id', 'snapshot'],
  input: ['input_tokens', 'n_context_tokens_total', 'prompt_tokens', 'total_input_tokens', 'input_token_count'],
  base: ['uncached_input_tokens', 'input_uncached_tokens', 'non_cached_input_tokens', 'input_tokens_uncached', 'input_tokens_no_cache'],
  reads: ['cached_input_tokens', 'cache_read_input_tokens', 'input_cached_tokens', 'cached_tokens', 'n_cached_context_tokens_total', 'cache_read_tokens', 'input_tokens_cache_read', 'input_tokens_cached', 'input_tokens_details_cached_tokens', 'prompt_tokens_details_cached_tokens'],
  writes: ['cache_creation_input_tokens', 'cache_write_input_tokens', 'input_cache_creation_tokens', 'input_tokens_cache_write', 'input_tokens_cache_creation'],
  shortWrites: ['cache_creation_5m_input_tokens', 'cache_creation_ephemeral_5m_input_tokens', 'ephemeral_5m_input_tokens', 'input_tokens_cache_write_5m', 'cache_creation_input_tokens_5m'],
  longWrites: ['cache_creation_1h_input_tokens', 'cache_creation_ephemeral_1h_input_tokens', 'ephemeral_1h_input_tokens', 'input_tokens_cache_write_1h', 'cache_creation_input_tokens_1h'],
  output: ['output_tokens', 'n_generated_tokens_total', 'completion_tokens', 'total_output_tokens', 'output_token_count'],
  requests: ['requests', 'num_model_requests', 'request_count', 'num_requests', 'n_requests', 'n_model_requests'],
  cost: ['cost_usd', 'cost', 'amount_value', 'amount_usd', 'total_cost_usd', 'total_cost', 'usd', 'amount', 'spend_usd', 'cost_in_usd', 'total_cost_in_usd'],
  cents: ['cost_cents', 'amount_cents', 'cost_usd_cents', 'amount_usd_cents'],
  currency: ['currency', 'amount_currency', 'currency_code']
};

function columns(header) {
  const names = header.map(s => s.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, ''));
  const found = {};
  for (const [key, variants] of Object.entries(aliases)) {
    const match = variants.find(n => names.includes(n));
    if (match) {
      if (names.indexOf(match) !== names.lastIndexOf(match)) throw new ScanError('headers');
      found[key] = names.indexOf(match);
      if (key === 'input') found.inclusive = match === 'total_input_tokens';
    }
  }
  if (!['input', 'base', 'reads', 'writes', 'shortWrites', 'longWrites', 'output', 'cost', 'cents'].some(k => k in found)) {
    throw new ScanError('headers');
  }
  return found;
}

const normalize = value => value.toLowerCase().trim().replace(/^(?:openai|anthropic)[\s/:.]+/, '')
  .replace(/[.\s_]+/g, '-').replace(/-\d{4}-?\d{2}-?\d{2}$/, '').replace(/-latest$/, '');
const modelIds = new Map(Object.keys(RATES).map(key => [normalize(key), key]));

function numeric(value, line, money = false) {
  if (!value) return 0;
  const clean = money ? value.replace(/^\$\s*/, '') : value;
  if (!/^(?:\d{1,3}(?:,\d{3})+|\d+|(?=\.\d))(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(clean)) {
    throw new ScanError('numeric', line);
  }
  const n = Number(clean.replaceAll(',', ''));
  if (n > Number.MAX_SAFE_INTEGER || (!money && !Number.isInteger(n))) throw new ScanError('numeric', line);
  return n;
}

// Normalize once per imported row, keeping only aggregate numeric data and
// known model IDs. Unrecognized line items require an explicit billed amount.
export function parseCSV(source) {
  let fields, width, count = 0, explicit = 0, requests = 0, hasRequests = false;
  const groups = new Map();
  for (const { row, line } of records(source)) {
    if (!fields) {
      fields = columns(row);
      width = row.length;
      continue;
    }
    if (row.length !== width) throw new ScanError('width', line);
    const field = key => row[fields[key]] ?? '';
    const number = key => numeric(field(key), line);
    const id = modelIds.get(normalize(field('model')));
    const rate = RATES[id];
    const currency = field('currency');
    if (currency && currency.toUpperCase() !== 'USD') throw new ScanError('currency', line);
    const billed = field('cost') || field('cents');
    if (!rate && !billed) throw new ScanError('model', line);
    const reads = number('reads');
    const writes = field('writes') ? number('writes') : number('shortWrites') + number('longWrites');
    const output = number('output');
    // OpenAI includes cache hits in input_tokens. Anthropic bills input,
    // creation, and read tokens separately. Explicit "total" always wins.
    const separate = field('base') !== '' || (id?.startsWith('claude') && !fields.inclusive);
    const tokens = (field('base') ? number('base') : number('input')) + (separate ? reads + writes : 0);
    if (reads + writes > tokens) throw new ScanError('cache', line);
    if (!billed && ![field('input'), field('base'), field('output'), field('reads'), field('writes'), field('shortWrites'), field('longWrites')].some(Boolean)) {
      throw new ScanError('empty', line);
    }
    if (!billed && !rate?.cheapAlt && (reads || writes)) throw new ScanError('pricing', line);
    const list = rate ? ((tokens - reads - writes + reads * (rate.cacheRead ?? 1) + writes * (rate.cacheWrite ?? 1)) * rate.in + output * rate.out) / MILLION : 0;
    const cost = billed ? numeric(billed, line, true) / (field('cost') ? 1 : 100) : list;
    if (billed) explicit++;
    if (field('requests')) hasRequests = true;
    requests += number('requests');
    const key = id && list > 0 ? id : 'other';
    const group = groups.get(key) ?? { cost: 0, frontier: 0, tokens: 0, reads: 0, writes: 0, output: 0 };
    group.cost += cost;
    if (rate?.cheapAlt) group.frontier += cost;
    group.tokens += tokens;
    group.reads += reads;
    group.writes += writes;
    group.output += output;
    groups.set(key, group);
    count++;
  }
  if (!count) throw new ScanError('empty');
  return { groups: [...groups], count, explicit, requests: hasRequests ? requests : null, hasCache: 'reads' in fields };
}

export function analyzeCSV(data, assumptions = ASSUMPTIONS, fx = FX) {
  if (typeof data === 'string') data = parseCSV(data);
  const { systemShare, routing, phatic } = { ...ASSUMPTIONS, ...assumptions };
  for (const value of [systemShare, routing, phatic]) check(value, 100);
  const breakdown = empty();
  let total = 0;
  const stats = { requests: data.requests, tokens: 0, reads: 0, frontier: 0, eligible: 0,
    unmodeled: 0, models: [], count: data.count, explicit: data.explicit, hasCache: data.hasCache };
  for (const [id, g] of data.groups) {
    const rate = RATES[id];
    total += g.cost;
    stats.tokens += g.tokens;
    stats.reads += g.reads;
    stats.frontier += g.frontier;
    if (rate) stats.models.push(id);
    if (!rate?.cheapAlt) {
      stats.unmodeled += g.cost;
      continue;
    }
    stats.eligible += g.cost * routing / 100;
    const system = Math.max(g.reads + g.writes, g.tokens * systemShare / 100);
    const { current, changes } = project(rate, { ...g, system, context: g.tokens - system, phatic, routing });
    // Preserve invoiced dollars, even with discounts, by applying relative deltas.
    for (const key of Object.keys(changes)) breakdown[key] += changes[key] * g.cost / current;
  }
  return summarize(total, breakdown, stats, fx);
}
