"""Dry-run a proposed rule against the historical case set.

The preview replays every case through `aelio_gate.Gate` — the same engine
that would enforce the rule in production — rather than reimplementing the
decision logic. A preview that used its own simulator would drift from the
gate the day either changed, and the number users trust least is the one that
turned out to be computed differently from the thing it predicted.

What it reports, per the console spec: cases affected, the calls that would
have been blocked, the saving with its arithmetic shown, and the
false-positive risk — the blocks that would have landed in sessions that
succeeded anyway. That last figure is displayed even when it is bad.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from aelio_gate.gate import Gate

from .constraints import Rule
from .events import LOOP_MARK, Case
from .metrics import is_resolved, terminal_activity
from .pricing import step_cost


@dataclass
class Block:
    case_id: str
    tool: str
    step: int                 # index into the case's tool sequence
    rule_id: str | None
    message: str | None
    in_resolved_case: bool    # the false-positive signal


@dataclass
class Saving:
    """What the rule would have avoided, and the arithmetic behind it."""
    tokens: int = 0
    usd: float | None = 0.0
    lines: list[str] = field(default_factory=list)   # the shown arithmetic
    upper_bound: bool = False
    prevented_calls: int = 0
    kind: str = "tokens"      # "tokens" | "prevention"


#: Rule types the gate can decide at dispatch. `response` and `init` are
#: whole-case shapes — "X eventually follows Y" cannot be judged at the moment
#: of the call, because the thing it requires has not happened yet. Offering
#: to *enforce* one would promise an action the gate cannot perform, so they
#: preview as detection-only.
ENFORCEABLE = {"precedence", "prohibition", "not_succession", "value",
               "freshness", "cost"}


@dataclass
class Preview:
    rule: Rule
    yaml: str
    cases_total: int
    cases_affected: int
    blocks: list[Block]
    saving: Saving
    false_positives: int
    fp_cases: list[str]
    valid: bool = True
    error: str | None = None
    enforceable: bool = True
    flagged: list[str] = field(default_factory=list)   # detection-only: cases hit

    @property
    def fp_rate(self) -> float | None:
        return None if not self.blocks else self.false_positives / len(self.blocks)


def _tool_steps(case: Case) -> list:
    return [e for e in case.events if e.kind == "execute_tool"]


def replay(rule: Rule, cases: list[Case]) -> list[Block]:
    """Run every case past a gate holding only this rule."""
    gate = Gate([rule])
    out: list[Block] = []
    for c in cases:
        resolved = is_resolved(c, terminal_activity(c))
        step = 0
        for e in c.events:
            if e.kind == "call_llm":
                gate.record_llm(c.case_id, e.in_tokens or 0, e.out_tokens or 0)
            elif e.kind == "execute_tool":
                import json as _json
                try:
                    args = _json.loads(e.args) if e.args else {}
                except (ValueError, TypeError):
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                d = gate.check_call(c.case_id, e.activity, args, ts_ns=e.ts)
                if d.blocked:
                    out.append(Block(c.case_id, e.activity, step, d.rule_id,
                                     d.message, resolved))
                else:
                    # Only calls that got through become history for the next
                    # decision — a blocked call never reaches the tool server.
                    gate.record_tool(c.case_id, e.activity, args, ts_ns=e.ts)
                step += 1
    return out


def _price(e) -> float | None:
    return step_cost(e.provider, e.model, e.in_tokens or 0, e.out_tokens or 0)


def _saving_repeat_cap(rule: Rule, cases: list[Case]) -> Saving:
    """A repeat cap removes the excess calls and the LLM turn that produced each."""
    cap = int(rule.params["max_tool_repeats"])
    only = rule.params.get("tool")
    s = Saving(lines=[])
    n_calls = 0
    for c in cases:
        run_tool, run_len = None, 0
        for e in c.events:
            if e.kind != "execute_tool":
                continue
            run_len = run_len + 1 if e.activity == run_tool else 1
            run_tool = e.activity
            if run_len > cap and (only is None or e.activity == only):
                n_calls += 1
                # the LLM step immediately preceding this call would not have run
                prev = _preceding_llm(c, e)
                if prev is not None:
                    s.tokens += (prev.in_tokens or 0) + (prev.out_tokens or 0)
                    p = _price(prev)
                    if p is None:
                        s.usd = None
                    elif s.usd is not None:
                        s.usd += p
    s.prevented_calls = n_calls
    label = f"{only} " if only else ""
    s.lines = [
        f"{n_calls} {label}calls beyond the {cap}-repeat cap would not have run",
        "each removes the LLM turn that produced it",
        f"= {s.tokens:,} tokens".replace(",", " "),
    ]
    return s


def _preceding_llm(case: Case, target):
    prev = None
    for e in case.events:
        if e is target:
            return prev
        if e.kind == "call_llm":
            prev = e
    return None


def _saving_token_ceiling(rule: Rule, cases: list[Case]) -> Saving:
    ceiling = int(rule.params["per_case_tokens"])
    s = Saving(lines=[])
    over = 0
    for c in cases:
        if c.tokens > ceiling:
            over += 1
            excess = c.tokens - ceiling
            s.tokens += excess
            # price the excess at the case's own blended rate
            if c.cost is None or not c.tokens:
                s.usd = None
            elif s.usd is not None:
                s.usd += c.cost * (excess / c.tokens)
    s.prevented_calls = over
    s.upper_bound = True
    s.lines = [
        f"{over} of {len(cases)} cases exceed {ceiling:,} tokens".replace(",", " "),
        "the ceiling halts each at the limit",
        f"= {s.tokens:,} tokens above the line".replace(",", " "),
    ]
    return s


def _saving_prevention(blocks: list[Block]) -> Saving:
    """Sequence rules prevent an unwanted action; the impact is the count."""
    return Saving(kind="prevention", prevented_calls=len(blocks),
                  usd=None, tokens=0,
                  lines=[f"{len(blocks)} calls prevented",
                         "a sequence rule changes what runs, not what it costs"])


def build(rule: Rule, cases: list[Case], yaml_text: str | None = None) -> Preview:
    """Dry-run `rule` and report everything the preview drawer needs."""
    from .constraints import dump_spec
    text = yaml_text if yaml_text is not None else dump_spec([rule]).strip()
    try:
        blocks = replay(rule, cases)
    except Exception as exc:                      # a malformed rule must not 500
        return Preview(rule, text, len(cases), 0, [], Saving(), 0, [],
                       valid=False, error=str(exc))

    affected = {b.case_id for b in blocks}
    if rule.type == "cost" and "max_tool_repeats" in rule.params:
        saving = _saving_repeat_cap(rule, cases)
    elif rule.type == "cost" and "per_case_tokens" in rule.params:
        saving = _saving_token_ceiling(rule, cases)
    else:
        saving = _saving_prevention(blocks)

    if (rule.type == "cost" and "per_case_tokens" in rule.params
            and saving.prevented_calls and not blocks):
        # A ceiling crossed by a case's final LLM turn has no call left to
        # stop. Reporting a saving beside zero blocks, unexplained, reads as
        # arithmetic that does not add up.
        saving.lines.append(
            "no call remained to stop: the ceiling was crossed by the last LLM "
            "turn in each of those cases, so the gate would flag, not block")

    enforceable = rule.type in ENFORCEABLE
    flagged: list[str] = []
    if not enforceable:
        # It cannot block, but it can still detect: report what it would flag.
        from .constraints import check_case
        for c in cases:
            if check_case(rule, c) is False:
                flagged.append(c.case_id)
        affected = set(flagged)
        saving = Saving(kind="detection", prevented_calls=len(flagged), usd=None,
                        lines=[f"{len(flagged)} of {len(cases)} cases would be flagged",
                               "a whole-case rule detects; it cannot block at dispatch"])

    fp = [b for b in blocks if b.in_resolved_case]
    return Preview(rule=rule, yaml=text, cases_total=len(cases),
                   cases_affected=len(affected), blocks=blocks, saving=saving,
                   false_positives=len(fp),
                   fp_cases=sorted({b.case_id for b in fp}),
                   enforceable=enforceable, flagged=flagged)
