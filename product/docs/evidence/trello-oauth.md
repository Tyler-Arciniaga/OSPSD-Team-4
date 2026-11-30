# Trello OAuth 2.0 (3LO) spike (#112, step 1)

The connector (`src/ospsd_team4_product/connectors/trello.py`) and our Trello
package (`access_token`, v1.2.0) were built against a fake Atlassian OAuth
server and a fake Trello (`tests/connections/trello_support.py`). Every
**live** check below needs a person with Power-Up admin access to a Trello
workspace and is **pending**: this page records what Trello's documentation
says, the default the code uses, and what to check live. Each default is one
named constant, so a live result is a one-line change.

- Date checked (documentation): 2026-11-30
- Checked by: documentation read only (live column: pending, Tyler Arciniaga)
- Sources:
  - Confidential client guide: https://developer.atlassian.com/cloud/trello/guides/rest-api/oauth-2-confidential-client-usage
  - Client configuration, authorization and rate-limit pages of the same guide
    (https://developer.atlassian.com/cloud/trello/guides/rest-api/), and the
    announcement https://community.developer.atlassian.com/t/oauth-2-0-3lo-is-now-available-for-trello/102691

## Answers

| | Question | What the documentation says (2026-11-30) | Default in the code | Live check |
| --- | --- | --- | --- | --- |
| (a) | Token URL | The page gives `https://auth.atlassian.com/oauth/token` in its endpoint list and code samples, and its prose also says to POST to `https://auth.atlassian.com/authorize/oauth/token`: the page is inconsistent | `TOKEN_URL = https://auth.atlassian.com/oauth/token` (`connectors/trello.py`) | pending: try both with a real code |
| (b) | Bearer API host | The only documented bearer example is `const TRELLO_URL = \`https://trello.com/${path}\`` with `GET /1/members/me?fields=id,username`. Key and token requests use `api.trello.com/1` | `BEARER_API_BASE = https://trello.com/1` (package `provider.py`), reused by the connector as `API_BASE`. Key/token mode keeps `https://api.trello.com/1` | pending: does `api.trello.com/1` accept a bearer token too? |
| (c) | `state` returned unchanged | Not documented | We send it and require it back unchanged: the connect flow already rejects a missing, unknown or reused `state` | pending |
| (d) | `localhost` callback | Not documented. Callbacks are described as pages under a domain you control, and the examples use an ngrok URL | Not relied on. Local runs need a public HTTPS URL (for example a tunnel) as `PUBLIC_BASE_URL` | pending: is `http://127.0.0.1:8000/v1/connections/trello/callback` accepted? |
| (e) | `audience` required | Not among the documented authorize parameters | Not sent | pending: does the consent page work without it? |
| (f) | `read:member:trello` for `members/me` | No scope-to-endpoint mapping is documented. The sample code requests `read:member:trello read:board:trello offline_access` | **Not requested.** If `members/me` answers 401 or 403 right after the exchange, nothing is stored and the callback page says `Connecting failed.` (`identity_rejected`, grant revoked). If the live check shows it is required, add `read:member:trello` to `SCOPES` and record why here | pending: **most likely to change the scopes** |
| (g) | `DELETE /1/tokens/{token}` revokes a 3LO token | Not documented for 3LO (the guide says only that the old Trello Auth token is revoked by the migration exchange) | `revoke` sends the call with the bearer token: a 2xx is `True`; anything else is `False` and the user is sent to `https://trello.com/u/<username>/account` (Applications) | pending: does the grant stop working afterwards? |
| (h) | Refresh token rotates | "Refresh tokens may only be used once and expire after 90 days." Access tokens "expire after 1 hour". Reusing a refresh token can be treated as a breach. No error code is listed | Every refresh saves the **new** refresh token, under the refresh lock. `invalid_grant`, or any 400 or 401 from the token endpoint on refresh, is `ReconnectRequired("revoked")`; a timeout, 5xx or 429 changes nothing | pending: confirm the error code of a used token |

Rate limits (documented): 100 requests per 10 seconds per token and 300 per
10 seconds per key. A 429 (`API_TOKEN_LIMIT_EXCEEDED`) is a retryable
`provider_error`. Listing boards costs one request plus one per board.

## Steps for the live check (Tyler)

1. In the Trello Power-Up admin, create a Power-Up and open its **OAuth 2.0**
   tab (the workspace restriction for Power-Up clients is in
   [DESIGN.md](../DESIGN.md#trello-oauth-20-limitations)). Register the
   callback `<PUBLIC_BASE_URL>/v1/connections/trello/callback`, enable
   `read:board:trello` and `offline_access`, and copy the client ID and secret
   ([DEPLOYMENT.md](../DEPLOYMENT.md#4-trello-the-oauth-20-client)).
2. Start the service with `TRELLO_CONNECTOR=ospsd_team4_product.connectors.trello:TrelloConnector`,
   `TRELLO_CLIENT_ID`, `TRELLO_CLIENT_SECRET` and a reachable `PUBLIC_BASE_URL`.
3. Connect (`POST /v1/connections/trello`, open the URL) and note, for each of
   (a) to (h) above, what happened. A failure at connect is logged as
   `connect_rejected` with a fixed reason (`identity_rejected`, `code_rejected`,
   `provider_unavailable`), never a token or Trello text.
4. Refresh twice (wait an hour, or shorten `REFRESH_MARGIN` locally) and
   confirm the second refresh used the first refresh's replacement.
5. Disconnect, then try the old access token against `GET /1/members/me`.
6. Put the answers in the **Live check** column, change the constants if
   needed, then publish the package tag `team-4-issue-tracker-trello-v1.2.0`
   and replace the `rev =` pin in `product/pyproject.toml` with that tag.
