"""TokenLeak Lab — stdlib-only Eval-backed LLM FinOps engine.

Modules
-------
sanitizer         Zero-trust local PII redactor + traffic histogram extractor.
ttl_simulator     Exact event-replay prompt-cache TTL net-ROI simulator.
pareto_engine     Recipe matrix replay + 4-Gate eval harness + Pareto winners.
report_generator  Self-contained interactive CTO Pareto HTML report.

Everything runs on the Python 3.9+ standard library. Live mode talks to the
OpenAI / Anthropic HTTP APIs through ``urllib.request`` only.
"""

__version__ = "0.1.0"

__all__ = ["sanitizer", "ttl_simulator", "pareto_engine", "report_generator", "__version__"]
