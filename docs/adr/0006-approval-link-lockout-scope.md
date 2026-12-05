# ADR-0006 · SMS approval links: lock only what an attempt can be tied to

**Status:** accepted (2026-12-03) · **Spec:** §13.3 ("3 attempts with a wrong or expired code block the approval").

**Context.** `GET /a/{code}` is reachable without login: the SMS link must open on Nino's phone. A *wrong*
code matches no link, so it cannot be tied to any approval. Blocking every pending approval after three
unknown codes would let anyone on the internet lock the owner out with three requests: a lockout DoS
(OWASP: prefer throttling and monitoring over lockout for unauthenticated input).

**Decision.**
1. **Attributable failures block** (spec rule kept): re-using a spent or expired link, and a wrong step-up
   OTP, count on that link; the 3rd failure closes *that* approval (`approval_bruteforce`, run cancelled).
2. **Unattributable failures never lock anything:** unknown codes are rate-limited per IP at the route
   (10/minute), every one is audited (`approval_link.invalid`), and the 3rd within one approval window
   raises a single alert (`approval_link.probing` + `attack_blocked` notification).
3. Guessing stays infeasible: 6 URL-safe characters = 64⁶ ≈ 6.9·10¹⁰ codes, single-use, ≤ 5 minutes,
   and a link only *opens* the card — approving still needs login and a button press (plus OTP at risk ≥ 60).

**Consequences.** No one can deny approvals without the owner's own link; probing is visible in the Audit Log
and on the owner's phone. Code: `control_plane/approvals/service.py`, tests: `tests/test_approval_links.py`.
