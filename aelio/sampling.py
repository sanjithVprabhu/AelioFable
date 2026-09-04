"""Sampling weights, so frequency claims survive contact with real pipelines.

The product's headline is *"variant 12 is 3% of your traffic and 22% of your
bill."* If the customer samples — most do at volume — counting retained rows
makes that sentence false.

Worse than uniform loss: the common tail-sampling policy is *"keep all traces
with errors"*, which systematically over-represents exactly the deviant
variants this product exists to surface. A rare-but-critical path can be
inflated tenfold, or vanish entirely.

OpenTelemetry's consistent probability sampling has the answer. A sampled span
carries a rejection threshold in W3C `tracestate` under the `ot` key:

    tracestate: ot=th:8;rv:9f1e...

`th` is a 56-bit threshold, hex, **left-aligned with trailing zeros omitted**.
The span's weight — its *adjusted count* — is:

    adjusted_count = 2^56 / (2^56 - T)      (i.e. 1/p)

Sum adjusted counts instead of counting rows and frequencies stay unbiased even
when the sampling policy varies by route or error status.
"""
from __future__ import annotations

MAX_TH = 1 << 56          # 2^56, the threshold space
HEX_DIGITS = 14           # 56 bits

#: A single span may legally carry a threshold implying it represents 2^56
#: population members. No real configuration samples at 1-in-72-quadrillion, so
#: such a value is a bug or an attack — and one span like it would swamp every
#: aggregate. Clamp, and count the clamps, so it is reported rather than hidden.
MAX_WEIGHT = 1_000_000.0


def parse_threshold(tracestate: str | None) -> int | None:
    """The 56-bit rejection threshold from `ot=th:<hex>`, or None if absent.

    None means *no weight is recoverable* — which is different from a weight of
    1, and the caller should say so rather than assume full sampling.
    """
    if not tracestate:
        return None
    for member in tracestate.split(","):
        member = member.strip()
        if not member.startswith("ot="):
            continue
        for kv in member[3:].split(";"):
            kv = kv.strip()
            if kv.startswith("th:"):
                h = kv[3:].strip()
                if not h:
                    return None
                # left-aligned: "8" means 0x8 followed by 13 zeros
                h = (h + "0" * HEX_DIGITS)[:HEX_DIGITS]
                try:
                    return int(h, 16)
                except ValueError:
                    return None
    return None


def adjusted_count(tracestate: str | None) -> float | None:
    """How many population members this retained span represents.

    Returns None when the span carries no sampling information, so the caller
    can distinguish "unsampled" from "unknown".
    """
    t = parse_threshold(tracestate)
    if t is None:
        return None
    if t <= 0:
        return 1.0                      # th:0 — everything kept
    if t >= MAX_TH:                     # nothing kept; should never be exported
        return None
    return MAX_TH / (MAX_TH - t)


class SamplingState:
    """What is known about sampling across a log — reported, never guessed."""

    def __init__(self) -> None:
        self.spans_with_weight = 0
        self.spans_without_weight = 0
        self.total_weight = 0.0
        self.clamped = 0

    def observe(self, weight: float | None) -> float:
        if weight is None:
            self.spans_without_weight += 1
            self.total_weight += 1.0
            return 1.0
        if weight > MAX_WEIGHT:
            self.clamped += 1
            weight = MAX_WEIGHT
        self.spans_with_weight += 1
        self.total_weight += weight
        return weight

    @property
    def spans(self) -> int:
        return self.spans_with_weight + self.spans_without_weight

    @property
    def is_sampled(self) -> bool:
        """True when at least one span reported a weight other than 1."""
        return self.spans_with_weight > 0 and self.effective_rate < 0.999

    @property
    def effective_rate(self) -> float | None:
        """Observed spans ÷ estimated population. 1.0 means nothing was
        dropped; 0.1 means roughly a tenth of traffic was retained."""
        if not self.spans or not self.total_weight:
            return None
        return self.spans / self.total_weight

    @property
    def coverage(self) -> float | None:
        """Share of spans that carried recoverable sampling information."""
        if not self.spans:
            return None
        return self.spans_with_weight / self.spans

    def describe(self) -> str:
        if not self.spans:
            return "no spans"
        if self.spans_with_weight == 0:
            return ("no sampling information present — counts are exact if "
                    "nothing was sampled, and understated if it was")
        rate = self.effective_rate or 1.0
        note = f"~{rate:.1%} of traffic retained; counts are weighted estimates"
        if self.spans_without_weight:
            note += (f"; {self.spans_without_weight:,} spans carried no weight "
                     "and were counted as one each")
        if self.clamped:
            note += (f"; {self.clamped:,} spans reported an implausible weight "
                     f"and were clamped to {MAX_WEIGHT:,.0f}")
        return note
