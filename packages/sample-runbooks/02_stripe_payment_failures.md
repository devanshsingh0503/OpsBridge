# Stripe Payment Failure Spike (`payment_intent.payment_failed`)

## Symptoms
- Sudden burst of `payment_intent.payment_failed` or `charge.failed` webhooks.
- Elevated `card_declined`, `processing_error`, or `api_connection_error` codes from Stripe.
- Checkout conversion rate drops sharply within 5–10 minutes.

## Likely Root Causes
- Bad billing release sending malformed currency, amount, or missing `payment_method`.
- Expired/revoked restricted Stripe API key or rotated webhook signing secret.
- Upstream card network / acquirer regional degradation on Stripe status page.

## Immediate Mitigation
1. Check https://status.stripe.com for active Stripe API or card network incidents.
2. Group recent failures by `decline_code` and `last_payment_error.code`.
3. Confirm recent checkout deploys did not alter `Stripe-Version` headers or idempotency keys.
4. For `authentication_required` spikes, verify 3DS/SCA return URL configuration.

## Severity & Escalation
- Default severity: **P0** when payment failure rate exceeds 10% for >5 minutes; **P1** for isolated regional declines.
- Notify Payments On-Call and Customer Support lead.
