"""TokenLeak Guard — Static AST & structural LLM token-leak detector for Python & TypeScript/JS."""

from .rules import RULES, Finding, Rule
from .scanner import scan_path, scan_source

__all__ = ["RULES", "Finding", "Rule", "scan_path", "scan_source"]
__version__ = "0.1.0"
