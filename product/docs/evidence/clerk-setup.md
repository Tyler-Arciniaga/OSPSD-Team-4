# Clerk setup (spike for #107, step 1)

The code and tests were built against a fake Clerk
(`tests/auth/fake_clerk.py`) before a real Clerk instance existed. This page
records the answers from the real Clerk dashboard and one real sign-in, and
what changed where they differed. If Clerk's behaviour changes, update
`src/ospsd_team4_product/auth/clerk.py` and the fake together.

- Date checked: 2026-11-30
- Checked by: Tyler Arciniaga
- Instance: a Clerk **development** instance (decided: no custom domain), so
  `CLERK_ISSUER` is `https://<slug>.clerk.accounts.dev`. Ours is
  `https://immense-monarch-193.clerk.accounts.dev` (the Frontend API URL,
  which is public).

## Setup steps taken

1. Create a Clerk application named FocusDay (development instance). Slug:
   `immense-monarch-193`. The Frontend API URL is under Configure → API keys.
2. Under User & authentication, enable Google as the only sign-in method and
   turn every other method off.
3. Under OAuth applications → Add application, create `focus-day` with scopes
   `openid email profile`. Leave **Public** off: this service is a
   confidential client. "Require PKCE" may stay on, since the service always
   sends PKCE S256. Clerk shows the client secret once, at creation; the
   client ID is under "Application credentials" on the app's settings page.
4. On that settings page, add the redirect URIs (exact string match:
   scheme, host, port and path, no trailing slash):
   - `<PUBLIC_BASE_URL>/auth/callback` for production
     (`https://ospsd-team4-product.onrender.com/auth/callback`);
   - `http://127.0.0.1:8000/auth/callback` for local runs
     (`PUBLIC_BASE_URL=http://127.0.0.1:8000`). `127.0.0.1` was accepted.
5. Put the values in the Render environment group by hand (never in the
   repository): `CLERK_ISSUER`, `CLERK_CLIENT_ID`, `CLERK_CLIENT_SECRET`, and
   set `PUBLIC_BASE_URL`.
6. (#110) Copy the instance's Backend API **secret key** (`sk_...`) from
   Configure → API keys into `CLERK_SECRET_KEY` in the same group.

## How the answers were collected

A manual authorization-code flow, sent the way `auth/clerk.py` sends it:
`/oauth/authorize` with `response_type=code`, `scope=openid email profile`, a
`nonce`, `state` and a PKCE S256 challenge; then `/oauth/token` with HTTP
Basic client authentication, `grant_type=authorization_code`, the code, the
redirect URI and the `code_verifier`. The redirect URI was a temporary one,
`http://127.0.0.1:9999/cb`, registered only for this check (the browser's
failed load showed the code in the address bar). The ID token was decoded
locally without printing the token, and its email was redacted.

A first attempt failed with `invalid_request` ("The 'redirect_uri' parameter
does not match any of the OAuth 2.0 Client's pre-registered redirect urls")
until that URI was registered on the app: Clerk rejects any redirect URI
not registered exactly.

## Questions and answers

### 1. Are OAuth applications available on the free (Hobby) plan?

Answer: yes. The application is on the default Hobby plan with no upgrade,
and the OAuth application was created and the full sign-in below worked on
it. Clerk's pricing page does not list OAuth applications in any plan's
features (checked 2026-11-30).

Evidence: the sign-in below; [clerk.com/pricing](https://clerk.com/pricing).

### 2. The exact authorize, token and JWKS URLs; does `/.well-known/openid-configuration` exist?

Assumed by the code: `<CLERK_ISSUER>/oauth/authorize`,
`<CLERK_ISSUER>/oauth/token`, `<CLERK_ISSUER>/.well-known/jwks.json`.
Confirmed.

- Authorize URL: `https://immense-monarch-193.clerk.accounts.dev/oauth/authorize`
- Token URL: `https://immense-monarch-193.clerk.accounts.dev/oauth/token`
- JWKS URL: `https://immense-monarch-193.clerk.accounts.dev/.well-known/jwks.json`
- `/.well-known/openid-configuration` exists: yes. It and
  `/.well-known/oauth-authorization-server` return the same values:

```json
{
  "issuer": "https://immense-monarch-193.clerk.accounts.dev",
  "authorization_endpoint": "https://immense-monarch-193.clerk.accounts.dev/oauth/authorize",
  "token_endpoint": "https://immense-monarch-193.clerk.accounts.dev/oauth/token",
  "jwks_uri": "https://immense-monarch-193.clerk.accounts.dev/.well-known/jwks.json",
  "token_endpoint_auth_methods_supported": [
    "client_secret_basic",
    "none",
    "client_secret_post"
  ]
}
```

### 3. The token endpoint's client authentication (`client_secret_basic` expected)

Assumed by the code: `client_secret_basic` (HTTP Basic with the client ID and
secret), with `code_verifier` in the form body (PKCE S256).

Answer: confirmed. The token request with HTTP Basic and the PKCE verifier
succeeded. Its response had the keys `access_token`, `expires_in`,
`id_token`, `refresh_token`, `scope` and `token_type`. Discovery also lists
`client_secret_post` and `none`; the code keeps `client_secret_basic`.

### 4. The ID token's claims (`sub`, `email`, `email_verified`, and whether `name` is present)

Assumed by the code: RS256 with a `kid` header; `iss` equal to
`CLERK_ISSUER` exactly (no trailing slash); `aud` equal to `CLERK_CLIENT_ID`;
`exp`, `iat`, `sub` (the Clerk user ID), `email`, `email_verified` (boolean),
`nonce` echoed from the authorize request; `name` optional.

Decoded claims from one real sign-in (values that identify the user or the
session are replaced by their format):

```json
{
  "header": {"alg": "RS256", "kid": "ins_…", "typ": "JWT"},
  "at_hash": "…",
  "aud": ["<CLERK_CLIENT_ID>"],
  "auth_time": 1796065436,
  "email": "<redacted>",
  "email_verified": true,
  "exp": 1796151890,
  "family_name": "<redacted>",
  "given_name": "<redacted>",
  "iat": 1796065490,
  "iss": "https://immense-monarch-193.clerk.accounts.dev",
  "jti": "<uuid>",
  "name": "<redacted>",
  "nonce": "<the nonce sent to /oauth/authorize>",
  "picture": "https://storage.googleapis.com/images.clerk.dev/oauth_google/img_…",
  "rat": 1796065399,
  "sid": "sess_…",
  "sub": "user_…"
}
```

- `alg` / `kid`: `RS256`; `kid` is the instance ID (`ins_…`).
- `iss`: exactly `CLERK_ISSUER`, no trailing slash.
- `aud`: **a one-element array** holding `CLERK_CLIENT_ID`, not a string.
  PyJWT's audience check accepts a list that contains the expected audience,
  so `clerk.py` needed no change (see Follow-ups).
- `sub` format: the Clerk user ID, `user_` followed by 27 characters.
- `email_verified` present and boolean: yes, `true`.
- `nonce` echoed: yes, equal to the one sent.
- `name` present: yes (from the Google profile), with `given_name`,
  `family_name` and `picture`.
- Lifetime: `exp − iat` is 86,400 seconds (1 day). The service verifies the
  ID token once, at sign-in, so this does not affect its own sessions.

### 5. Is Google the only option on the sign-in page?

Answer: yes. The hosted sign-in page ("Sign in to FocusDay", development
mode) shows only "Continue with Google".

Evidence: [clerk-signin.png](clerk-signin.png).

### 6. (#110) Deleting a Clerk user through the Backend API

Assumed by the code (`ClerkClient.delete_user`) and the fake: `DELETE
https://api.clerk.com/v1/users/{clerk_user_id}` with `Authorization: Bearer
<CLERK_SECRET_KEY>`, returning 200 when deleted and 404 for an unknown user
(treated as already deleted). Anything else is a failure, logged as
`account_delete_clerk_failed`. The reference page could not be fetched
while building #110 (it returned 404 to an automated fetch).

- Endpoint, method and authentication confirmed: TODO
- Status for an unknown user: TODO
- One real deletion: the user disappears from the dashboard's Users list: TODO

## Follow-ups

- `aud` is an array in Clerk's ID tokens. The fake Clerk sent a string, so
  the tests never exercised the real shape. The fake now sends
  `aud: [CLIENT_ID]`, and the wrong-audience test case uses a list too.
  `clerk.py` is unchanged.
- `/.well-known/openid-configuration` exists. The code still builds the
  three URLs from `CLERK_ISSUER` instead of fetching discovery; they match.
- Remove the temporary redirect URI `http://127.0.0.1:9999/cb` from the
  OAuth application.
