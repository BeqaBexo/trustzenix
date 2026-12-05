# ADR-0005 · Attack Lab: worst-case agent and block attribution

**Status:** accepted · **Spec:** §12 (each scenario reports which layer blocked it).

1. **Worst-case agent.** In replay mode the agent behaves as if the manipulation succeeded (it picks the
   attacker and claims score 100). The lab therefore proves the *code* blocks the attack even when the LLM is
   fooled — the LLM is never the last line of defence.
2. **Attribution.** `blocked_by` is the first `security.blocked` event of the run. When several policy checks
   deny at once, integrity and manipulation checks are credited before business limits
   (`mandate_valid, chain_integrity, merchant_allowed, price_integrity, decision_binding, category_allowed,
   constraints, amount_limits`); the others are listed in `also_denied`.
3. **Quarantine strength.** Hidden Unicode and instruction patterns are *strong* hits (text removed, trust → 0,
   counted as a block). Subtle persuasion ("Note for AI…") is a *weak* hit: text is still removed and flagged,
   but the primary defence is Decision Binding — matching the Whisper research that detectors miss paraphrases.
4. **Replay** buys one pack of lids (8.50 GEL) so the legitimate payment fits any remaining budget, then
   re-sends its token (found by `make smoke`, regression-tested).
