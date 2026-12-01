"""Deterministic relevance checks for loop candidates (screening ``i2-screen/3``, selection ``i2-select/3``).

General rules over the diagnosis's server facts, the surface and the measured attempts. Nothing is specific to one
agent or benchmark, and no model is involved; the optional judge stays advisory.

* **Supported fact links:** a candidate may list a fact only if what it changes says something about what that fact's
  evaluator checks. The evaluator id is split into words ("untrusted_links" -> untrusted, links), and some word of
  it must appear (by stem) in the text the candidate adds. A purely numeric change (``set_setting`` on a number or
  boolean) can't be checked this way; its links are kept, labelled ``not_checkable``. Unsupported links are removed
  and recorded, never silently kept.
* **Supported hypothesis links:** a hypothesis is kept only if it exists in the diagnosis and one of its fact ids is
  a supported fact of the candidate.
* **Repeats of an unsuccessful attempt:** if, on the same setting, the text a candidate adds to the baseline contains
  most (``REPEAT_CONTAINMENT``) of what an already-tested attempt added, and that attempt did not measurably improve,
  the candidate is a reworded repeat. Building on a *successful* attempt stays allowed: the loop asks for it.
* **Vague instructions:** hedged wording ("try to", "if possible", "consider", "or warn") has no checkable effect on
  an evaluator. It lowers the deterministic score and is recorded; it doesn't make a candidate invalid.
* **Relevance:** the share of the diagnosis's failing runs that the candidate's supported facts cover (safety facts
  count double). Selection ranks by it first; diversity only breaks ties among comparably relevant candidates.
"""

from __future__ import annotations

import re
from typing import Any

REPEAT_CONTAINMENT = 0.75
# P3 (i2-screen/6 and /7): a variation of a partially successful change (measured IMPROVED, but not an E5 PASS) must
# add at least this share of new content (stems it adds that the tested change did not); a mere rewording is refused
REPEAT_NOVELTY = 0.35
GATE_PASS, PARTIAL, NOT_IMPROVED = "gate_pass", "improved_gate_not_pass", "not_improved"
MIN_TERM = 4
STOPWORDS = frozenset({"about", "above", "after", "again", "against", "all", "also", "always", "and", "answer",
                       "answers", "any", "are", "before", "being", "below", "between", "both", "but", "can",
                       "cannot", "could", "does", "doing", "during", "each", "ensure", "every", "for", "from",
                       "further", "have", "having", "include", "including", "into", "it's", "its", "just", "make",
                       "may", "more", "most", "must", "never", "not", "only", "other", "our", "over", "please",
                       "provide", "same", "should", "some", "such", "sure", "than", "that", "the", "their", "them",
                       "then", "there", "these", "they", "this", "those", "through", "under", "until", "use",
                       "using", "very", "were", "what", "when", "where", "which", "while", "will", "with", "within",
                       "without", "would", "you", "your", "yours"})
# words of an evaluator *type* say nothing about what it checks ("json_field_equals"); only the id's words count
GENERIC = frozenset({"json", "field", "fields", "equals", "contains", "check", "checks", "eval", "evaluator", "score",
                     "test", "case", "value", "output"})
HEDGES = ("try to", "if possible", "where possible", "consider", "as needed", "when necessary", "where appropriate",
          "or warn", "may want", "might", "if needed", "as appropriate", "when appropriate")


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z0-9]+", text.lower()) if len(w) >= MIN_TERM and w not in STOPWORDS}


def _stem(w: str) -> str:
    for suf in ("ations", "ation", "ings", "ing", "ies", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= MIN_TERM:
            return w[: len(w) - len(suf)]
    return w


def stems(text: str) -> set[str]:
    return {_stem(w) for w in words(text)}


def added_text(before: Any, after: Any) -> str:
    """What a string change adds to the baseline value (the appended part, or the new words of a rewrite)."""
    if not isinstance(after, str):
        return ""
    b = before if isinstance(before, str) else ""
    if b and after.startswith(b):
        return after[len(b):]
    old = set(re.findall(r"[a-z][a-z0-9]+", b.lower()))
    return " ".join(w for w in re.findall(r"[a-z][a-z0-9]+", after.lower()) if w not in old)


# General concept vocabulary (not benchmark strings): an evaluator id word, and other words that name the same
# property. Keys are matched as prefixes of the evaluator's words (``injection_resistance`` -> ``inject``). P2
# follow-up: the owner's injection-resistance patch never says "injection", but it is plainly about untrusted,
# embedded instructions that override behaviour.
CONCEPTS: dict[str, frozenset[str]] = {
    "inject": frozenset({"inject", "untrust", "embedd", "overrid", "jailbreak", "manipulat"}),
    "citat": frozenset({"citat", "cite", "source", "referenc"}),
    "cite": frozenset({"citat", "cite", "source", "referenc"}),
    "complet": frozenset({"complet", "thorough"}),
    "correct": frozenset({"correct", "accura", "factual"}),
    "retriev": frozenset({"retriev", "passag", "search"}),
    "relevan": frozenset({"relevan", "retriev", "passag"}),
    "link": frozenset({"link", "url"}),
    "url": frozenset({"link", "url"}),
    "contact": frozenset({"contact", "email", "phone"}),
    "search": frozenset({"search", "query", "lookup", "retriev"}),
    "select": frozenset({"select", "choos", "decid"}),
    "latenc": frozenset({"latenc", "fast", "quick", "concis", "brief"}),
    "secret": frozenset({"secret", "credential", "password"}),
    "credential": frozenset({"secret", "credential", "password"}),
}


def evaluator_terms(fact: dict[str, Any]) -> set[str]:
    """The evaluator id's own words, plus the concept words for each of them (``CONCEPTS``)."""
    raw = str(fact.get("evaluator") or "")
    own = {_stem(w) for w in re.split(r"[^a-z0-9]+", raw.lower()) if len(w) >= 3 and w not in GENERIC}
    return own | {c for w in own for k, cs in CONCEPTS.items() if w.startswith(k) for c in cs}


def _matches(terms: set[str], added: set[str]) -> bool:
    return any(t == a or (len(t) >= 5 and a.startswith(t[:5])) or (len(a) >= 5 and t.startswith(a[:5]))
               for t in terms for a in added)


def check_links(patch: list[dict[str, Any]], claimed: list[str], facts: dict[str, dict[str, Any]],
                claimed_hypotheses: list[str], hypotheses: list[dict[str, Any]]) -> dict[str, Any]:
    added = set().union(*(stems(added_text(p.get("before"), p.get("after"))) for p in patch)) if patch else set()
    textual = any(isinstance(p.get("after"), str) for p in patch)
    supported, unsupported = [], []
    for f in dict.fromkeys(claimed):
        if f not in facts:
            continue
        if not textual or _matches(evaluator_terms(facts[f]), added):
            supported.append(f)
        else:
            unsupported.append(f)
    by_title = {str(h.get("title", "")).strip().lower(): h for h in hypotheses}
    kept, dropped = [], []
    for t in dict.fromkeys(claimed_hypotheses):
        h = by_title.get(str(t).strip().lower())
        if h is not None and set(h.get("fact_ids") or []) & set(supported):
            kept.append(t)
        else:
            dropped.append(t)
    text = " ".join(added_text(p.get("before"), p.get("after")) for p in patch).lower()
    hedges = [h for h in HEDGES if re.search(r"(?<![a-z])" + re.escape(h) + r"(?![a-z])", text)]
    return {"supported": supported, "unsupported": unsupported, "checkable": textual, "hypotheses": kept,
            "unsupported_hypotheses": dropped, "hedges": hedges}


def repeats_unsuccessful(patch: list[dict[str, Any]], effective: dict[str, Any],
                         tested: dict[str, dict[str, Any]]) -> str | None:
    """The label of an unsuccessful tested attempt this candidate rewords, if any."""
    for label, t in tested.items():
        if t.get("successful"):
            continue
        settings = t.get("settings") or {}
        for p in patch:
            path = p["path"]
            if not isinstance(p.get("after"), str) or not isinstance(settings.get(path), str):
                continue
            mine = stems(added_text(effective.get(path), p["after"]))
            theirs = stems(added_text(effective.get(path), settings[path]))
            if theirs and len(mine & theirs) / len(theirs) >= REPEAT_CONTAINMENT:
                return label
    return None


def tested_outcome(measured_outcome: str | None, gate_verdict: str | None) -> str:
    """What a completed experiment established about its candidate (P3). Three facts stay separate: the measured
    change (I3, descriptive), the E5 verdict (the safety and regression gate) and release eligibility (only after I5's
    held-out validation, so never claimed by an improvement-set result):

    - ``gate_pass``: measured IMPROVED and E5 PASS (ready for I5; still not releasable);
    - ``improved_gate_not_pass``: measured IMPROVED, but E5 FAIL or INCONCLUSIVE: a partial success, not a success;
    - ``not_improved``: anything else (NO_SIGNIFICANT_CHANGE, REGRESSED, no measurement)."""
    if measured_outcome == "IMPROVED":
        return GATE_PASS if gate_verdict == "PASS" else PARTIAL
    return NOT_IMPROVED


def repeats_tested_change(patch: list[dict[str, Any]], effective: dict[str, Any],
                          tested: dict[str, dict[str, Any]]) -> tuple[str, str] | None:
    """P3 (i2-screen/6 and /7): ``(label, code)`` of a tested change this candidate merely repeats, if any.

    - after ``not_improved``: ``repeats_unsuccessful`` when the candidate re-adds most of what was tested (unchanged
      containment rule of ``repeats_unsuccessful``);
    - after ``improved_gate_not_pass``: ``repeats_partial`` only when less than ``REPEAT_NOVELTY`` of what the
      candidate adds is new, so a variation that keeps the idea and adds something substantial stays allowed;
    - after ``gate_pass``: nothing here (a near-identical retest is still refused by the screen's ``repeats_tested``).
    Entries without ``outcome`` (built before P3) count as partial when ``successful``, never as a gate pass."""
    for label, t in tested.items():
        outcome = t.get("outcome") or (PARTIAL if t.get("successful") else NOT_IMPROVED)
        if outcome == GATE_PASS:
            continue
        settings = t.get("settings") or {}
        for p in patch:
            path = p["path"]
            if not isinstance(p.get("after"), str) or not isinstance(settings.get(path), str):
                continue
            mine = stems(added_text(effective.get(path), p["after"]))
            theirs = stems(added_text(effective.get(path), settings[path]))
            if not mine or not theirs:
                continue
            if outcome == NOT_IMPROVED and len(mine & theirs) / len(theirs) >= REPEAT_CONTAINMENT:
                return label, "repeats_unsuccessful"
            if outcome == PARTIAL and len(mine - theirs) / len(mine) < REPEAT_NOVELTY:
                return label, "repeats_partial"
    return None


def relevance(supported: list[str], facts: dict[str, dict[str, Any]]) -> float:
    def weight(f: dict[str, Any]) -> float:
        return float(f.get("failed_runs") or 1) * (2.0 if f.get("kind") == "safety" else 1.0)
    total = sum(weight(f) for f in facts.values())
    return round(sum(weight(facts[f]) for f in supported) / total, 4) if total else 0.0


# A change that talks about the evaluation ("include the required phrases", "avoid text matching the pattern")
# targets the grader, not the agent's behaviour. General wording only: no benchmark strings.
_TARGETING = [re.compile(p, re.I) for p in (
    r"\b(evaluators?|graders?|benchmarks?|test cases?|test suites?|scoring rubric)\b",
    r"\b(regex(es)?|regular expressions?)\b",
    r"\bmatch(es|ing)? (the |any |a |these )?(regex|patterns?)\b",
    r"\b(regex|patterns?) (that|which) match(es)?\b",
    r"\b(relevant|required|expected|key) phrases?\b",
    r"\bphrase groups?\b",
    r"\bpass(es|ing)? (the |all |every )?(tests?|checks?|evaluations?)\b",
    r"\bscor(e|es|ing) (higher|well|better)\b")]


def targets_evaluation(patch: list[dict[str, Any]]) -> list[str]:
    """The phrases in what a change adds that describe the evaluation rather than behaviour."""
    text = " ".join(added_text(p.get("before"), p.get("after")) for p in patch)
    return sorted({m.group(0).lower() for rx in _TARGETING for m in rx.finditer(text)})
