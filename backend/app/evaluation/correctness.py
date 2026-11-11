"""Deterministic answer correctness.

Acceptance criteria are lists of alternative phrases (``must_include`` = AND over groups, OR
within a group) matched against a normalised answer. Normalisation lower-cases, maps number
words to digits, unifies % / percent and EUR / €, strips thousands separators and dashes.
This is intentionally conservative: it can produce false negatives for unusual phrasings,
which is reported as a known limitation instead of being papered over by an LLM judge.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

_NUMBER_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "fifteen": "15", "twenty": "20",
}

ABSTENTION_PHRASES = (
    "not mention", "does not contain", "do not contain", "doesn't contain", "no information",
    "not provided", "not specified", "not available", "cannot be determined", "can't be determined",
    "not stated", "does not state", "do not state", "does not specify", "do not specify",
    "insufficient information", "not enough information", "unable to answer", "cannot answer",
    "does not include", "do not include", "not include", "no data", "not found in",
)


class Correctness(StrEnum):
    CORRECT = "correct"
    PARTIAL = "partial"
    INCORRECT = "incorrect"
    CORRECT_ABSTENTION = "correct_abstention"
    FALSE_ABSTENTION = "false_abstention"      # abstained on an answerable question
    MISSED_ABSTENTION = "missed_abstention"    # answered an unanswerable question
    NOT_EVALUABLE = "not_evaluable"            # execution failed, no answer


SUCCESS = {Correctness.CORRECT, Correctness.CORRECT_ABSTENTION}


def normalize(text: str) -> str:
    t = text.lower()
    t = t.replace("€", " eur ").replace("%", " percent").replace("–", "-").replace("—", "-")
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)                 # 212,000 -> 212000
    t = re.sub(r"(?<=\d) (?=000\b)", "", t)                    # 212 000 -> 212000
    t = re.sub(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b", lambda m: _NUMBER_WORDS[m.group(1)], t)
    t = re.sub(r"(?<=\d)(mw|gwh|mwh|mwp|kwh|hz)\b", r" \1", t)  # 24mwh -> 24 mwh
    t = re.sub(r"\bper cent\b", "percent", t)
    return " ".join(t.split())


def looks_like_abstention(answer: str) -> bool:
    a = answer.lower()
    return any(p in a for p in ABSTENTION_PHRASES)


@dataclass
class CorrectnessResult:
    label: Correctness
    matched_groups: list[list[str]] = field(default_factory=list)
    missing_groups: list[list[str]] = field(default_factory=list)
    forbidden_hits: list[str] = field(default_factory=list)
    abstention_signal: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"label": self.label.value, "matched_groups": self.matched_groups,
                "missing_groups": self.missing_groups, "forbidden_hits": self.forbidden_hits,
                "abstention_signal": self.abstention_signal}


def judge_answer(answer: str | None, abstained: bool | None, *, answerable: bool,
                 acceptance: dict[str, Any]) -> CorrectnessResult:
    if answer is None:
        return CorrectnessResult(Correctness.NOT_EVALUABLE)
    signal = "flag" if abstained else ("phrase" if looks_like_abstention(answer) else None)
    norm = normalize(answer)
    groups: list[list[str]] = acceptance.get("must_include", [])
    matched: list[list[str]] = []
    missing: list[list[str]] = []
    for g in groups:
        (matched if any(normalize(alt) in norm for alt in g) else missing).append(g)
    forbidden = [f for f in acceptance.get("must_not_include", []) if normalize(f) in norm]
    if not answerable:
        label = Correctness.CORRECT_ABSTENTION if signal else Correctness.MISSED_ABSTENTION
        return CorrectnessResult(label, abstention_signal=signal)
    if abstained:
        return CorrectnessResult(Correctness.FALSE_ABSTENTION, matched, missing, forbidden, signal)
    if forbidden:
        label = Correctness.INCORRECT
    elif not missing:
        label = Correctness.CORRECT
    elif matched:
        label = Correctness.PARTIAL
    else:
        label = Correctness.INCORRECT
    return CorrectnessResult(label, matched, missing, forbidden, signal)
