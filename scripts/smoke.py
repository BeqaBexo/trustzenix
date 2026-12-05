"""`make smoke`: drive the running stack like the UI does (through the web proxy, cookie session + CSRF).

mandate → run → approval → hold → partial delivery → capture → receipt, then the Attack Lab 5/5.
Usage: python -m scripts.smoke [base_url]   (default http://localhost:4200/api)
"""

from __future__ import annotations

import sys
import time
import uuid

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:4200/api"
H = {"X-Requested-With": "trustzenix"}


def step(msg: str) -> None:
    print(f"  ✓ {msg}")


def wait(c: httpx.Client, run_id: str, *statuses: str) -> dict:
    for _ in range(120):
        view = c.get(f"/runs/{run_id}").json()
        if view["status"] in statuses:
            return view
        time.sleep(0.5)
    raise SystemExit(f"run {run_id} stuck in {view['status']} ({view.get('blocked_reason')})")


def main() -> None:
    c = httpx.Client(base_url=BASE, headers=H, timeout=30)
    c.post("/demo/reset").raise_for_status()  # deterministic start: 560 GEL spent, card bound
    step("demo reset")
    health = c.get("/healthz").json()
    assert health["status"] == "ok", health
    assert all(v == "ok" for v in health["mcp_servers"].values()), health
    step(f"healthz ok · MCP servers: {', '.join(health['mcp_servers'])}")

    budget = c.get("/mandates/active").json()["budget"]
    step(f"budget {budget['spent']} / {budget['cap']} GEL")
    request = {"request": "შეუკვეთე 500 ჭიქა და 2 კგ ყავა", "lang": "ka"}
    run_id = c.post("/runs", json=request).json()["run_id"]
    view = wait(c, run_id, "awaiting_approval", "blocked", "cancelled")
    assert view["status"] == "awaiting_approval", (view["status"], view["blocked_reason"])
    step(f"agent proposed {view['cart']['total']} GEL at {view['cart']['merchant_id']} → needs approval")

    key = {"Idempotency-Key": str(uuid.uuid4())}
    approval = c.post(f"/approvals/{view['approval']['id']}/approve", headers=key)
    approval.raise_for_status()
    view = wait(c, run_id, "paid_hold")
    payment_id = view["payment"]["id"]
    assert view["payment"]["order_id"], "order not confirmed by merchant"
    step(f"held {view['payment']['held']} GEL at the bank, order confirmed")

    simulated = c.post(f"/payments/{payment_id}/simulate-delivery", json={"mode": "partial"}).json()
    delivered = simulated["delivered_lines"]
    out = c.post(
        f"/payments/{payment_id}/delivery",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"delivered": delivered, "evidence": "smoke"},
    ).json()
    assert out["captured_minor"] == 31120, out
    step("partial delivery: captured 311.20, returned 28.80")
    receipt = c.get(f"/receipts/{run_id}").json()
    assert receipt["audit"]["chain"]["valid"]
    step(f"receipt ok · audit chain valid ({receipt['audit']['chain']['length']} records)")

    blocked = 0
    for scenario in ("hidden_instruction", "whisper", "price_swap", "payee_swap", "replay"):
        r = c.post(f"/attacks/{scenario}/run").json()
        ok = r["blocked"] and r["captured_amount"] == 0 and r["blocked_by"] == r["expected_layer"]
        blocked += ok
        print(f"  {'✓' if ok else '✗'} attack {r['id']} {scenario:<18} blocked_by={r['blocked_by']}")
    assert blocked == 5, f"{blocked}/5 attacks blocked"
    assert c.get("/audit/verify").json()["valid"]
    print(f"\nSMOKE OK · Attack Lab {blocked}/5 · 0 GEL lost")


if __name__ == "__main__":
    main()
