"""Exact event-replay Prompt Cache TTL Net-ROI simulator.

Replays every request timestamp in order and tracks cache state exactly:

* A request at time ``t`` is a **hit** iff a cache entry exists that was
  written strictly before ``t`` and ``t < expires_at``.
* **Miss** -> the static prefix is (re)written at the provider's write
  multiplier and ``expires_at = t + ttl``.
* **Hit** -> the static prefix is billed at the read multiplier.
  - ``window="sliding"`` (Anthropic's documented behaviour: *"the cache is
    refreshed for no additional cost each time the cached content is used"*)
    sets ``expires_at = t + ttl`` on every hit.
  - ``window="fixed"`` keeps ``expires_at = last_write + ttl`` (conservative
    model for providers/gateways that do not refresh on read).
* The dynamic (per-request) suffix is always billed at the base input rate.
* Prefixes shorter than the provider minimum cacheable length are never cached.

Costs are input-side only, because caching never changes output tokens.

Rate-card multipliers are relative to the model's base input price:

    Anthropic: 5m write 1.25x · 1h write 2.0x · read 0.10x
    OpenAI   : automatic caching, write 1.0x · read 0.50x

Any policy that costs more than ``no_cache`` is flagged with a
``NEGATIVE ROI WARNING`` and is never recommended.
"""

import argparse
import json
import sys
from collections import OrderedDict

POLICIES = OrderedDict([
    ("no_cache", None),
    ("ephemeral_5m", 300),
    ("ephemeral_1h", 3600),
])

RATE_CARDS = {
    "anthropic": {
        "write": {"ephemeral_5m": 1.25, "ephemeral_1h": 2.0},
        "read": 0.10,
        "window": "sliding",
        "min_cacheable_tokens": 1024,
    },
    "openai": {
        "write": {"ephemeral_5m": 1.0, "ephemeral_1h": 1.0},
        "read": 0.50,
        "window": "sliding",
        "min_cacheable_tokens": 1024,
    },
}

#: Reference base input price (USD per 1M tokens) used when none is given.
DEFAULT_INPUT_PRICE_PER_MTOK = 3.0


def _dyn(dynamic_tokens, i):
    if isinstance(dynamic_tokens, (list, tuple)):
        return dynamic_tokens[i]
    return dynamic_tokens


def replay(timestamps, static_tokens, dynamic_tokens, policy, provider="anthropic",
           input_price_per_mtok=DEFAULT_INPUT_PRICE_PER_MTOK, window=None, rate_card=None):
    """Replay one policy over a request stream.

    Returns a dict with exact cost, hit/miss counts and the per-request event
    list (``"hit"`` / ``"write"`` / ``"uncached"``).
    """
    if policy not in POLICIES:
        raise ValueError("unknown policy %r" % policy)
    card = rate_card or RATE_CARDS[provider]
    window = window or card.get("window", "sliding")
    if window not in ("sliding", "fixed"):
        raise ValueError("window must be 'sliding' or 'fixed'")
    if isinstance(dynamic_tokens, (list, tuple)) and len(dynamic_tokens) != len(timestamps):
        raise ValueError("dynamic_tokens list must match timestamps length")
    if any(b < a for a, b in zip(timestamps, timestamps[1:])):
        raise ValueError("timestamps must be sorted ascending")

    price = input_price_per_mtok / 1e6
    ttl = POLICIES[policy]
    cacheable = ttl is not None and static_tokens >= card.get("min_cacheable_tokens", 0)

    cost = 0.0
    hits = writes = 0
    events = []
    written_at = None
    expires_at = None
    for i, t in enumerate(timestamps):
        d = _dyn(dynamic_tokens, i)
        if not cacheable:
            cost += (static_tokens + d) * price
            events.append("uncached")
            continue
        if written_at is not None and written_at < t < expires_at:
            hits += 1
            cost += (static_tokens * card["read"] + d) * price
            events.append("hit")
            if window == "sliding":
                expires_at = t + ttl
        else:
            writes += 1
            cost += (static_tokens * card["write"][policy] + d) * price
            events.append("write")
            written_at = t
            expires_at = t + ttl

    n = len(timestamps)
    return OrderedDict([
        ("policy", policy),
        ("window", window),
        ("requests", n),
        ("cache_hits", hits),
        ("cache_writes", writes),
        ("hit_rate_pct", round(100.0 * hits / n, 2) if n else 0.0),
        ("cost_usd", cost),
        ("cost_per_1k_usd", (cost / n * 1000.0) if n else 0.0),
        ("events", events),
    ])


def simulate(timestamps, static_tokens, dynamic_tokens, provider="anthropic",
             input_price_per_mtok=DEFAULT_INPUT_PRICE_PER_MTOK, window=None,
             monthly_requests=None, endpoint="endpoint", rate_card=None):
    """Compare no_cache / ephemeral_5m / ephemeral_1h and recommend the cheapest.

    ``monthly_requests`` scales the exact replayed per-request cost to a monthly
    figure; if omitted it is projected from the observed window's request rate.
    """
    ts = sorted(float(t) for t in timestamps)
    if not ts:
        raise ValueError("no timestamps")
    if isinstance(dynamic_tokens, (list, tuple)) and list(timestamps) != ts:
        order = sorted(range(len(timestamps)), key=lambda i: float(timestamps[i]))
        dynamic_tokens = [dynamic_tokens[i] for i in order]

    n = len(ts)
    span = ts[-1] - ts[0]
    if monthly_requests is None:
        monthly_requests = n * (30 * 86400.0 / span) if span > 0 else n

    results = OrderedDict()
    for pol in POLICIES:
        r = replay(ts, static_tokens, dynamic_tokens, pol, provider, input_price_per_mtok, window, rate_card)
        r["monthly_cost_usd"] = r["cost_usd"] / n * monthly_requests
        results[pol] = r

    base = results["no_cache"]["cost_usd"]
    warnings = []
    for pol, r in results.items():
        delta = ((r["cost_usd"] - base) / base * 100.0) if base else 0.0
        r["delta_vs_no_cache_pct"] = round(delta, 2)
        r["negative_roi"] = pol != "no_cache" and r["cost_usd"] > base + 1e-12
        if r["negative_roi"]:
            warnings.append(
                "NEGATIVE ROI WARNING: %s on '%s' INCREASES input cost by +%.1f%% vs no_cache "
                "(%d writes / %d requests) -> blocked." % (pol, endpoint, delta, r["cache_writes"], n)
            )

    best = min(results, key=lambda p: (round(results[p]["cost_usd"], 12), list(POLICIES).index(p)))
    return OrderedDict([
        ("endpoint", endpoint),
        ("provider", provider),
        ("static_prefix_tokens", static_tokens),
        ("mean_dynamic_tokens", (sum(dynamic_tokens) / n) if isinstance(dynamic_tokens, (list, tuple)) else dynamic_tokens),
        ("requests", n),
        ("window_seconds", span),
        ("monthly_requests", monthly_requests),
        ("policies", results),
        ("recommended_policy", best),
        ("recommended_savings_pct", round(-results[best]["delta_vs_no_cache_pct"], 2)),
        ("warnings", warnings),
    ])


def simulate_histogram(histogram, static_tokens_by_endpoint, dynamic_tokens_by_endpoint,
                       provider="anthropic", input_price_per_mtok=DEFAULT_INPUT_PRICE_PER_MTOK):
    """Run :func:`simulate` for every endpoint in a sanitizer traffic histogram."""
    out = OrderedDict()
    for ep, h in histogram.items():
        if ep not in static_tokens_by_endpoint:
            continue
        out[ep] = simulate(h["timestamps"], static_tokens_by_endpoint[ep], dynamic_tokens_by_endpoint[ep],
                           provider=provider, input_price_per_mtok=input_price_per_mtok, endpoint=ep)
    return out


def _strip_events(report):
    rep = json.loads(json.dumps(report))
    for r in rep["policies"].values():
        r.pop("events", None)
    return rep


def main(argv=None):
    p = argparse.ArgumentParser(prog="tokenleak_lab.ttl_simulator",
                                description="Exact event-replay prompt cache TTL net-ROI simulator.")
    p.add_argument("--histogram", required=True, help="traffic_histogram.json from the sanitizer")
    p.add_argument("--endpoint", required=True)
    p.add_argument("--static-tokens", type=int, required=True)
    p.add_argument("--dynamic-tokens", type=int, required=True)
    p.add_argument("--provider", choices=sorted(RATE_CARDS), default="anthropic")
    p.add_argument("--input-price", type=float, default=DEFAULT_INPUT_PRICE_PER_MTOK, help="USD per 1M input tokens")
    p.add_argument("--window", choices=["sliding", "fixed"], default=None)
    p.add_argument("--monthly-requests", type=float, default=None)
    args = p.parse_args(argv)

    with open(args.histogram, encoding="utf-8") as fh:
        hist = json.load(fh)
    if args.endpoint not in hist:
        p.error("endpoint %r not in histogram (have: %s)" % (args.endpoint, ", ".join(hist)))
    rep = simulate(hist[args.endpoint]["timestamps"], args.static_tokens, args.dynamic_tokens,
                   provider=args.provider, input_price_per_mtok=args.input_price, window=args.window,
                   monthly_requests=args.monthly_requests, endpoint=args.endpoint)
    for w in rep["warnings"]:
        sys.stderr.write(w + "\n")
    json.dump(_strip_events(rep), sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
