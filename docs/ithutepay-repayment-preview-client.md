# IthutePay repayment preview client

The new internal module integrates with IthutePay PR #96's
`POST /api/v1/payments/collections/loan-repayment-preview` endpoint.
It is deliberately not wired into a LoanHub router, real loan model, worker or
production environment. It accepts only explicitly fabricated repayment fixtures.

Use a separately approved test application and dedicated test API key with
exclusive `payments:collections:test` scope; do not reuse a live credential or
Batlokoa handshake secret. `PreviewConfiguration` is disabled by default.
The approved HTTPS origin is fixed to api.pay.ithute.co.ls; activation requires the
endpoint to be deployed and the dedicated application provisioned.

The client signs exact JSON body bytes with IthutePay's existing X-IPB timestamp,
nonce and HMAC contract. It refuses redirects, oversized/compressed responses,
duplicate JSON fields, incorrect amounts, unexpected response fields and any
true financial authorization flag. The response fingerprint is checked against
the configured merchant/application and the exact synthetic snapshot as of the
current Lesotho date. This is correlation, not payment evidence.

No actual loan ownership lookup, authoritative balances, durable idempotency,
or verified consent are provided. A separate authorized domain service and
certified payment-evidence integration are required before any real loan records
can be synchronized. Do not use this module to apply repayments or infer card
balances. Existing Batlokoa commercial arrangements and direct M-PESA paths
are unchanged.
