# 0021. A payment gateway for credits (and refunds)

**Status:** accepted; built and tested against a fake and against replayed copies of SSLCommerz's documented answers. **Not yet run against the real SSLCommerz sandbox.**

## Context
Credits (ADR 0019) were bought only by paying the platform's own bKash/Nagad number and having staff paste the platform's payment SMS. That
needs a person in the loop and has no refund path. A payment gateway (cards, bKash, Nagad and banking behind one hosted checkout) removes
the person and can give money back. ADR 0020 forbids Hubbly holding customer money, so the gateway has to be used in a way that keeps that true.

## Decision
* **A gateway only ever sells Hubbly's own service.** The gateway pays Hubbly's own merchant account, which is Hubbly's revenue for credit
  (a voucher for Hubbly's service). It is never a way to fund a wallet, pay a seller or hold a balance: `fintech.start_topup` refuses any
  provider that is not the practice provider (practice mode) or a custody provider (live mode), and the wallet webhook ignores gateways.
* **A `Provider` interface, one class per gateway** (`apps/fintech/providers`): `start`, `verify`, `parse_webhook`, `refund`, `refund_status`.
  A payment is any object with `ref, amount, currency, user, provider_ref, bank_ref`, so a wallet `Intent` and a credits `TopUp` both work.
  The practice (`fake`) provider implements all of it, so the whole flow runs in dev and in tests. `sslcommerz` is the first real one.
* **Settled only by asking the gateway.** The browser returning from the gateway (a cross-site POST, `/api/credits/return/<ref>/<outcome>/`) and
  the gateway's IPN (`/api/credits/webhooks/<provider>/`) are both only nudges that make us look the payment up (`tran_id` = the top-up's own
  `ref`). Credit posts only when the gateway reports `VALID`/`VALIDATED` for exactly this top-up, in BDT, for exactly this amount, and not
  flagged high-risk. A mismatch or a risky payment never credits by machine: the top-up is flagged `RISK_REVIEW` and appears in the staff
  queue, where a person may approve it by hand (labelled as the staff member's word). Credit posts once (idempotent `ref`), so the return,
  the IPN and the page polling can all fire.
* **The IPN signature is not relied on.** SSLCommerz's v4 documentation does not describe `verify_sign` (only the old v3.5 page does). Because every
  IPN is answered by a server-to-server lookup, a forged IPN can at worst make us ask the gateway a question it controls.
* **Nothing is lost by starting over.** Before a gateway top-up is replaced or cancelled we ask the gateway first (the person may have paid and
  the notice not arrived), and a payment that arrives after a cancel is still credited: they really paid. A gateway top-up is never settled by an
  SMS or a staff click (except to approve a flagged payment), so one payment cannot become two credits.
* **Refunds: staff only, in full, to the way it was paid, while the credit is unspent.** The credit is taken back first (so it cannot be
  spent while the refund is on its way) and the gateway asked in the same transaction; if the gateway refuses, nothing changes. Status
  `refunding` becomes `refunded` when the gateway says so. A gateway answer of `cancelled` is ambiguous in its documentation, so it is flagged
  `REFUND_REVIEW` for a person, never taken as done or failed. A bKash/Nagad-number top-up cannot be refunded through a gateway (that money went
  straight to the platform's own wallet): staff send it back by hand and adjust the credit.
* **Off unless configured.** `SSLCOMMERZ_STORE_ID`, `SSLCOMMERZ_STORE_PASSWD` (and `SSLCOMMERZ_SANDBOX`, default true) switch it on; `API_PUBLIC_URL`
  tells the gateway where to call back. The practice gateway is offered in practice mode only. Credits are enabled when either the SMS route or a gateway exists.

## Not yet verified
Field names, URLs and answer shapes come from the v4 documentation, not from a real sandbox run. Open points: whether the sandbox accepts Hubbly's
placeholder customer fields (email is optional here; there is no postal address), whether the `logistic_*` fields the docs list as mandatory are
really required, the `verify_sign` algorithm for v4, and the live host's IP allow-list for refunds. Run one sandbox payment, one failed payment and one refund end to end before using real money.
