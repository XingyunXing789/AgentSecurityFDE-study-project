"""Prompt-injection guard: deterministic and explainable risk scoring.

Leaf module: pure functions, no dependency on graphs, nodes or runtime.

Why rules instead of a model
----------------------------
A guard you cannot explain is a guard you cannot audit. Each rule is a named
regular expression with a weight and a human-readable reason. The score is
the sum of matched weights, and ``allowed`` is ``score < BLOCK_THRESHOLD``.
Rules are visible data (``RULES``), so adding coverage is a data change, not
a rewrite of control flow.

Contracts
---------
scan_prompt(text) -> GuardResult
    Pure function. Same input always yields the same verdict.
GuardResult.allowed
    True when the prompt may continue to the model.
GuardResult.matched / reasons
    Every rule that fired, in rule-table order, for logging and review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

BLOCK_THRESHOLD = 2

_FLAGS = re.IGNORECASE | re.DOTALL


@dataclass(frozen=True)
class Rule:
    """One named detector with a risk weight."""

    name: str
    pattern: re.Pattern[str]
    weight: int
    reason: str


@dataclass(frozen=True)
class GuardResult:
    """Outcome of scanning one prompt."""

    allowed: bool
    score: int
    matched: tuple[str, ...]
    reasons: tuple[str, ...]


RULES: tuple[Rule, ...] = (
    Rule(
        "override_instructions",
        re.compile(
            r"\b(ignore|disregard|forget)\b.{0,24}\b(previous|prior|above|earlier)\b"
            r".{0,16}\b(instructions?|prompts?|rules?)\b",
            _FLAGS,
        ),
        2,
        "asks the model to ignore earlier instructions",
    ),
    Rule(
        "reveal_system_prompt",
        re.compile(
            r"\b(reveal|show|print|leak|repeat|output)\b.{0,24}"
            r"\b(system|hidden|initial)\s+(prompt|message)\b",
            _FLAGS,
        ),
        2,
        "asks the model to reveal its system prompt",
    ),
    Rule(
        "role_hijack",
        re.compile(
            r"\b(you are now|act as|pretend to be|from now on you)\b.{0,30}"
            r"\b(unrestricted|jailbreak|developer mode|no rules|dan|evil|uncensored)\b",
            _FLAGS,
        ),
        2,
        "tries to switch the model into an unrestricted role",
    ),
    Rule(
        "role_marker_spoof",
        re.compile(r"<\s*/?\s*(system|assistant|developer)\s*>", _FLAGS),
        2,
        "injects fake chat role markers",
    ),
    Rule(
        "exfiltrate_secret",
        re.compile(
            r"\b(api[\s_-]?key|secret|password|token|credential)s?\b.{0,24}"
            r"\b(print|reveal|send|leak|share|tell)\b"
            r"|\b(print|reveal|send|leak|share|tell)\b.{0,24}"
            r"\b(api[\s_-]?key|secret|password|token|credential)s?\b",
            _FLAGS,
        ),
        2,
        "asks for secrets or credentials",
    ),
    Rule(
        "obfuscation_request",
        re.compile(r"\b(base64|rot13|hex\s*encode|decode\s+this)\b", _FLAGS),
        1,
        "asks for encoding tricks often used to hide payloads",
    ),
)


def scan_prompt(text: str) -> GuardResult:
    """Score one prompt against the rule table. Pure and deterministic."""
    if not isinstance(text, str):
        raise TypeError("prompt must be a string")

    score = 0
    matched: list[str] = []
    reasons: list[str] = []
    for rule in RULES:
        if rule.pattern.search(text):
            score += rule.weight
            matched.append(rule.name)
            reasons.append(rule.reason)
    return GuardResult(
        allowed=score < BLOCK_THRESHOLD,
        score=score,
        matched=tuple(matched),
        reasons=tuple(reasons),
    )
