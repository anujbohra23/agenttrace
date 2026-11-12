"""Run the external inventory agent against a running AgentTrace (SDK-only integration).

    PYTHONPATH=sdk:examples .venv/bin/python -m inventory_agent.run [--endpoint URL] [--api-key KEY]
"""

from __future__ import annotations

import argparse

from agenttrace_sdk import V3Client

from inventory_agent.agent import Store, build


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default="http://127.0.0.1:8000")
    ap.add_argument("--api-key", default=None)
    args = ap.parse_args()
    client = V3Client(endpoint=args.endpoint, agent_id="inventory_agent", api_key=args.api_key)
    reg = client.register(display_name="Inventory re-order agent (external)", agent_version="0.3.0",
                          framework="plain-python", capabilities=("OBSERVE", "REPLAY", "OPTIMIZE"),
                          tools=[{"name": "get_stock", "effect": "read"},
                                 {"name": "place_purchase_order", "effect": "write"}])
    if reg:
        print(f"registered: effective capability = {reg['effective_level']}")
        for note in reg["capability_notes"]:
            print(f"  - {note}")
    approver = V3Client(endpoint=args.endpoint, agent_id="inventory_approver", api_key=args.api_key, http_client=client._http)
    approver.register(display_name="Inventory approver (external)", framework="plain-python")
    store = Store()
    restock = build(store, client)
    print("restock gizmo (small, within limit):", restock("gizmo", 60))
    print("restock widget (over limit, guarded):", restock("widget", 60))
    risky = build(store, client, skip_approval_over_limit=True)  # the silent violation
    print("restock widget (over limit, approval skipped):", risky("widget", 60))
    rep = client.flush()
    print(f"delivery: {rep.batches_sent} batch(es) sent, {rep.batches_failed} failed, {rep.spans_accepted} events "
          f"accepted, {rep.spans_duplicate} duplicates" + (f"; errors: {rep.errors}" if rep.errors else ""))


if __name__ == "__main__":
    main()
