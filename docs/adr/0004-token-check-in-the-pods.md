# ADR 0004: On Google Cloud the pods check the token

Status: Proposed (2026-12-24). It waits for the owner's approval. Tested only locally, with keys made by the tests.

## Context

On AWS the load balancer validates the Cognito token and the pods have no token code. The load balancer of GKE has no equivalent for the tokens of an outside issuer: its policies use client certificates, the sign-in product of Google or a service of our own.

## Decision

- The HTTP services verify the ID token themselves, before any business code. Only `/health` and the CORS preflight of a known route need no token.
- The rules are fixed in the code: algorithm RS256, a known signing key, the exact issuer and client id, `token_use` = `id`, and the expiry with 60 seconds of tolerance.
- The public signing keys of Cognito are kept for 1 hour. If Cognito does not answer, the copy is valid up to 24 hours. They are read at most once a minute, whatever the requests ask for.
- Any doubt refuses the request: 401 for a bad token, 503 with an alert when there are no keys to check it with.
- The services do not start on Google Cloud without the issuer and the client id. On AWS the check stays off and nothing changes.

## Consequences

- A request that does not pass through the public entrance needs a token too.
- No AWS credential is needed: the keys are public.
- The pods need to reach Cognito over the internet.
- The 401 has the JSON error shape, with the code `UNAUTHORIZED`. On AWS it is the answer of the load balancer.
- The check refuses by default, and its tests cover each rule.

## Alternatives considered

- **A service of our own, called by the load balancer.** One more service to run and protect, with the same code.
- **API Gateway.** It validates these tokens, but it does not reach private pods easily.
- **Identity-Aware Proxy.** It has its own sign-in, so the users would not enter as they do today.
