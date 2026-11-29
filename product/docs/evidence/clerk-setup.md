# Clerk setup (spike for #107, step 1)

> **TODO (human):** fill in every answer below from the real Clerk dashboard
> and one real sign-in. The code and tests were built against a fake Clerk
> (`tests/auth/fake_clerk.py`) that assumes the answers marked "Assumed".
> If a real answer differs, update `src/ospsd_team4_product/auth/clerk.py`
> and the fake together.

- Date checked: TODO
- Checked by: TODO
- Instance: a Clerk **development** instance (decided: no custom domain), so
  `CLERK_ISSUER` is `https://<slug>.clerk.accounts.dev`.

## Setup steps taken

1. Create a Clerk application (development instance). TODO: note the slug.
2. Under sign-in methods, enable Google only and turn every other method off.
3. Create an OAuth application (confidential client) with redirect URI
   `<PUBLIC_BASE_URL>/auth/callback`, scopes `openid email profile`.
4. Put the values in the Render secret group (never in the repository):
   `CLERK_ISSUER`, `CLERK_CLIENT_ID`, `CLERK_CLIENT_SECRET`, and set
   `PUBLIC_BASE_URL`.

## Questions and answers

### 1. Are OAuth applications available on the free (Hobby) plan?

Answer: TODO

Evidence (dashboard screenshot or docs link): TODO

### 2. The exact authorize, token and JWKS URLs; does `/.well-known/openid-configuration` exist?

Assumed by the code: `<CLERK_ISSUER>/oauth/authorize`,
`<CLERK_ISSUER>/oauth/token`, `<CLERK_ISSUER>/.well-known/jwks.json`.

- Authorize URL: TODO
- Token URL: TODO
- JWKS URL: TODO
- `/.well-known/openid-configuration` exists: TODO (if it does, paste its
  `issuer`, `authorization_endpoint`, `token_endpoint`, `jwks_uri` and
  `token_endpoint_auth_methods_supported`)

### 3. The token endpoint's client authentication (`client_secret_basic` expected)

Assumed by the code: `client_secret_basic` (HTTP Basic with the client ID and
secret), with `code_verifier` in the form body (PKCE S256).

Answer: TODO

### 4. The ID token's claims (`sub`, `email`, `email_verified`, and whether `name` is present)

Assumed by the code: RS256 with a `kid` header; `iss` equal to
`CLERK_ISSUER` exactly (no trailing slash); `aud` equal to `CLERK_CLIENT_ID`;
`exp`, `iat`, `sub` (the Clerk user ID), `email`, `email_verified` (boolean),
`nonce` echoed from the authorize request; `name` optional.

Decoded claims from one real sign-in (redact the email and any token): TODO

- `alg` / `kid`: TODO
- `iss`: TODO
- `aud`: TODO
- `sub` format: TODO
- `email_verified` present and boolean: TODO
- `nonce` echoed: TODO
- `name` present: TODO

### 5. Is Google the only option on the sign-in page?

Answer: TODO

Evidence (screenshot of the hosted sign-in page): TODO

## Follow-ups

- TODO: anything that differed from the assumptions above, and the change made.
