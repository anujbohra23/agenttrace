"""Install the trusted adapters shipped with this repository (idempotent). Called from code only."""

from __future__ import annotations

_done = False


def install_all() -> None:
    global _done
    if _done:
        return
    from finance_workflow import adapters as finance
    from refund_agent import adapters as refund

    refund.install()
    finance.install()
    _done = True
