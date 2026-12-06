# ADR-0031 · Changing the bound card, binding a Flitt card

**Status:** accepted (2026-12-06) · builds on ADR-0015 (step-up), ADR-0028 §D (Flitt rail).

## Context
Before this ADR, the only way to change the card was to sign the mandate again ("Limits & mandate"), and
nobody would find it there. A superseded card's token stayed saved at the bank. A Flitt card could not be
bound at all: only demo companies paid with Flitt's test token.

## Decision
1. **"Change card" (TBC)** on Settings → Payments: `POST /mandates/card/change`.
   - The active mandate is signed again with the **same terms**, so no limit grows. The bank's page opens for
     the new card.
   - The old card keeps paying until the new one is confirmed. If the person abandons the change, the old
     card stays.
   - After `binding/refresh` confirms the new card, the old card's token is deleted at the bank
     (`delete_card`). This happens after the commit, never inside a DB transaction. It is audited as
     `mandate.old_card_deleted` or `mandate.old_card_delete_failed`.
2. **Flitt card**: `POST /mandates/card/flitt` opens Flitt's hosted checkout (`/api/checkout/url/`,
   `preauth: Y`, `required_rectoken: Y`, 0.10 GEL).
   - On return (`?flitt=back`), `POST /mandates/card/flitt/refresh` reads Flitt's own status; the redirect
     proves nothing.
   - Only an approved hold that carries a token is accepted. The hold is released, and the token is stored
     encrypted with its mask (`mandates.flitt_token_enc`, `flitt_card_mask`; migration 0041).
   - A declined card stores nothing. Flitt has no call to delete a token, so a replaced one is forgotten.
3. **Security.** Both changes are sensitive:
   - two-factor authentication must be set up (outside demo mode);
   - a step-up within the last 5 minutes is required (the UI asks for the code itself);
   - card details are entered only on the bank's or Flitt's page.
4. **Cards are kept apart.** A new mandate version carries the Flitt card over, so changing the TBC card does
   not drop the Flitt card.
5. **Contract double.** The Flitt double gained `/api/checkout/url/` and a test checkout page that issues a
   token per card. The double declines amounts ending in 13, as before.

## Consequences
- Tests: `tests/test_cards.py` covers the change with old-token deletion, an abandoned change, a Flitt bind,
  a declined Flitt card, and the Flitt card surviving a TBC change.
- For real Flitt, the user puts `FLITT_MODE=live` and the merchant credentials in `.env`. The same flow then
  opens Flitt's real checkout.
