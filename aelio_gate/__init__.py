"""aelio-gate: runtime enforcement at tool dispatch.

Pre-call: forbidden tools are removed from the schema list the model sees.
Post-call: argument value, freshness and cost rules checked; a block returns a
structured error the model can read and recover from — never a crash. Every
decision is recorded and exportable as an OTel-shaped span.
"""

from .gate import Decision, Gate, SessionState  # noqa: F401
