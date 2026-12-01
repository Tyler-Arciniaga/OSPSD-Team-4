# Trello OAuth 2.0 (3LO) spike (#112, step 1)

The connector (`src/ospsd_team4_product/connectors/trello.py`) and our Trello
package (`access_token`, v1.2.0) were built against a fake Atlassian OAuth
server and a fake Trello (`tests/connections/trello_support.py`), then checked
live against a real Trello app. This page records what Trello's documentation
says, the default the code uses, and what the live check found. Each default
is one named constant.

- Date checked (documentation): 2026-11-30
- Date checked (live): 2026-11-30 to 2026-12-01
- Checked by: Tyler Arciniaga (live), with a confidential OAuth 2.0 client on
  a Trello app in his workspace, scopes `read:board:trello` and
  `offline_access`, callback `http://127.0.0.1:8000/v1/connections/trello/callback`
- How: the connector's own requests sent by hand with `curl` (same authorize
  parameters with PKCE S256, same JSON token body, same bearer calls and
  revoke call). Only status codes, OAuth error codes, scopes and counts were
  recorded, never a token.
- Sources:
  - Confidential client guide: https://developer.atlassian.com/cloud/trello/guides/rest-api/oauth-2-confidential-client-usage
  - Client configuration, authorization and rate-limit pages of the same guide
    (https://developer.atlassian.com/cloud/trello/guides/rest-api/), and the
    announcement https://community.developer.atlassian.com/t/oauth-2-0-3lo-is-now-available-for-trello/102691

## Answers

| | Question | What the documentation says (2026-11-30) | Default in the code | Live check |
| --- | --- | --- | --- | --- |
| (a) | Token URL | The page gives `https://auth.atlassian.com/oauth/token` in its endpoint list and code samples, and its prose also says to POST to `https://auth.atlassian.com/authorize/oauth/token`: the page is inconsistent | `TOKEN_URL = https://auth.atlassian.com/oauth/token` (`connectors/trello.py`) | **Confirmed.** `oauth/token` exchanged a real code (200, PKCE verifier and client secret accepted). `authorize/oauth/token` answered 404 with a non-JSON body: the prose is wrong. No change |
| (b) | Bearer API host | The only documented bearer example is `const TRELLO_URL = \`https://trello.com/${path}\`` with `GET /1/members/me?fields=id,username`. Key and token requests use `api.trello.com/1` | `BEARER_API_BASE = https://trello.com/1` (package `provider.py`), reused by the connector as `API_BASE`. Key/token mode keeps `https://api.trello.com/1` | **Confirmed.** `GET /1/members/me` with the bearer token: 200 on `trello.com/1` and 200 on `api.trello.com/1`. On `trello.com/1`, boards, a board's lists and a list's cards were each 200. No change |
| (c) | `state` returned unchanged | Not documented | We send it and require it back unchanged: the connect flow already rejects a missing, unknown or reused `state` | **Confirmed.** The callback carried our `state` unchanged |
| (d) | `localhost` callback | Not documented. Callbacks are described as pages under a domain you control, and the examples use an ngrok URL | Not relied on | **Accepted.** The app's OAuth 2.0 tab saved `http://127.0.0.1:8000/v1/connections/trello/callback`, and consent redirected to it. Local runs need no tunnel |
| (e) | `audience` required | Not among the documented authorize parameters | Not sent | **Not required.** The consent page loaded and approval worked without it |
| (f) | `read:member:trello` for `members/me` | No scope-to-endpoint mapping is documented. The sample code requests `read:member:trello read:board:trello offline_access` | **Not requested** | **Not needed.** The granted scope was `offline_access read:board:trello`, and `members/me?fields=id,username` answered 200. `SCOPES` unchanged |
| (g) | `DELETE /1/tokens/{token}` revokes a 3LO token | Not documented for 3LO (the guide says only that the old Trello Auth token is revoked by the migration exchange) | `revoke` sends the call with the bearer token: a 2xx is `True`; anything else is `False` and the user is sent to `https://trello.com/u/<username>/account` (Applications) | **Does not revoke.** With a live access token it answered **400**; the access token still worked (200) and its refresh token still refreshed (200). So `revoke` returns `False` on every disconnect and the user always gets the remove-by-hand link. No code change: that fallback is the designed path |
| (h) | Refresh token rotates | "Refresh tokens may only be used once and expire after 90 days." Access tokens "expire after 1 hour". Reusing a refresh token can be treated as a breach. No error code is listed | Every refresh saves the **new** refresh token, under the refresh lock. Any 400, 401 or **403** from the token endpoint on refresh is `ReconnectRequired("revoked")`; a timeout, 5xx or 429 changes nothing | **Rotates, with a reuse window.** Every refresh returned a new refresh token (two chained refreshes, both 200, `expires_in` 3600). A used refresh token was still **accepted** (200, new tokens) a few minutes after use, and reusing it did not invalidate the newest tokens. The next day the same used tokens were refused with **403** `unauthorized_client` ("refresh_token is invalid"), not `invalid_grant`. An unused refresh token still refreshed the next day. **Code changed:** a 403 was a retryable 502 forever; it is now a refusal (reconnect on refresh, failed connect on exchange) |

Rate limits (documented): 100 requests per 10 seconds per token and 300 per
10 seconds per key. A 429 (`API_TOKEN_LIMIT_EXCEEDED`) is a retryable
`provider_error`. Listing boards costs one request plus one per board.

## Writes need `write:board:trello`

The progress step deletes cards the user marks done. Live, with a token
granted only `read:board:trello offline_access`, `DELETE /1/cards/{id}`
answered **403**. `SCOPES` now also requests `write:board:trello`, and the
OAuth 2.0 tab must tick **Write boards**
([DESIGN.md, Trello OAuth 2.0 limitations](../DESIGN.md#trello-oauth-20-limitations)).
The `(f)` row above records the scopes granted during the check, before this
change.

## Not checked live

- A delete with a token that has `write:board:trello` (the fake Trello
  allows it; the live 403 above was the read-only case).
- The length of the refresh-token reuse window: somewhere between a few
  minutes and the next day.
- The whole flow through the running service (`POST /v1/connections/trello`,
  callback, list selection, a focus day).

## Steps for the live check

1. In the Trello apps admin (https://trello.com/apps/admin; Power-Ups are
   now called apps), open the app and its **OAuth 2.0** tab. Set the client
   security type to **Confidential** (the default is Public, which has no
   secret), add the callback, tick only **Read boards**
   (`read:board:trello`; `offline_access` is not in the table and is
   requested in the authorize URL), **Save**, then copy the client ID and
   secret ([DEPLOYMENT.md](../DEPLOYMENT.md#4-trello-the-oauth-20-client)).
2. Build the authorize URL as `TrelloConnector.authorize_url` does, approve,
   and take `code` and `state` from the callback address.
3. Exchange the code at each token URL, call `members/me` on both hosts,
   list boards, lists and cards, refresh twice, reuse a used refresh token
   (at once and the next day), then revoke a live token and try it and its
   refresh token again.
4. After the check, remove the app's access under Applications at
   `trello.com/u/<username>/account`.
5. Publish the package tag `team-4-issue-tracker-trello-v1.2.0` and replace
   the `rev =` pin in `product/pyproject.toml` with that tag.
