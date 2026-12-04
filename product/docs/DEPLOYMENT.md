# Deploying the product service

How `ospsd-team4-product` gets from a commit on `main` to a running Render
service, and the one-time setup only a human can do. The pipeline is a copy
of the HW2 service's (`docs/DEPLOYMENT.md`), parametrized for the product.
It reuses the HW2 release tooling and never touches the HW2 service, its
Terraform state or its GitHub environments.

## Overview

| Piece | Product | HW2 counterpart |
| --- | --- | --- |
| Image | `ghcr.io/tyler-arciniaga/ospsd-team4-product`, built from `product/` | `ospsd-team4-issue-service` |
| Checks | `.github/workflows/ci-product.yml` | `ci.yml` |
| Release | `.github/workflows/release-product.yml` | `release.yml` |
| Image check before deploy | `product/scripts/disposable_env.sh` | `scripts/disposable_env.sh` |
| Smoke check after deploy | `product/scripts/smoke_check.py` | `scripts/smoke_check.sh` |
| Terraform | `product/infra/`, HCP workspace `ospsd-team4-product-render` | `infra/`, `ospsd-team4-render` |
| Terraform workflows | `product-terraform-plan.yml`, `product-terraform-apply.yml` | `terraform-plan.yml`, `terraform-apply.yml` |
| GitHub environments | `product-production`, `product-disposable`, `product-infrastructure` | `render-*` |
| Concurrency group | `render-product-<target>` | `render-<target>` |

Release stages: `resolve`, `ci` (product checks on the exact commit),
`build` (push once, then check that image by digest in a disposable
container), `deploy` (Render runs `<image>@<digest>`, `/readyz` must report
the commit), `smoke` (readiness, and signed-out requests to the user
endpoints must get 401 `unauthenticated`),
`record` (a GitHub Deployment, `success` only if the smoke check passed).

The release runs on pushes to `main` that change `product/` or the product
workflows. A push that changes neither starts no product release. Every
merge to `main` still starts the HW2 release, which redeploys the unchanged
HW2 image (accepted).

### Production and disposable

| | Production (`ospsd-team4-product`) | Disposable (`ospsd-team4-product-disposable`) |
| --- | --- | --- |
| Connectors | The real Trello (#112), Google Calendar (#113) and Dropbox (#114) connectors; each user connects their own accounts | The fake connectors |
| Credentials | The linked environment group | None; not linked to the group |
| Smoke check | Ready on the commit; signed-out `POST /v1/focus-day`, `GET /v1/connections` and `GET /v1/me` get 401 `unauthenticated` | The same |
| Created by | Always | `disposable` ticked on the apply workflow |

Since sign-in (#107) and per-user connections (#111) every focus-day run
belongs to a signed-in user and uses that user's connected accounts. The
release has neither, so the smoke check cannot run a focus day: the
propose, confirm and replay flow is tested in process
(`tests/test_focus_day.py`). After a release that changes it, sign in on
the deployed service and run one focus day by hand.

### Configuration and secrets

| Value | Kind | Where it is set |
| --- | --- | --- |
| `TRELLO_CONNECTOR`, `DROPBOX_CONNECTOR`, `DEFAULT_TIMEZONE` | Configuration | `product/infra/main.tf` |
| `GOOGLE_CALENDAR_CONNECTOR` (#113) | Configuration | `product/infra/main.tf`: `ospsd_team4_product.connectors.google_calendar:from_env` in production, the fake connector on the disposable service |
| `TOKEN_ENCRYPTION_KEYS` (#111) | Secret | Production: product Render environment group, by hand (product README, "Configuration", for how to generate one). Disposable: a throwaway key in `product/infra/main.tf` |
| `GOOGLE_CALENDAR_CLIENT_ID`, `GOOGLE_CALENDAR_CLIENT_SECRET` (#113) | Secret | Product Render environment group, by hand, from the Web application OAuth client of [step 2](#2-google-calendar-oauth-client) (not the one Clerk uses). Not needed on the disposable service |
| `DROPBOX_APP_KEY`, `DROPBOX_APP_SECRET` (#114) | Secret | Product Render environment group, by hand. The Dropbox OAuth app's identity ([step 3](#3-dropbox-the-oauth-app)), not one user's |
| `TRELLO_CLIENT_ID`, `TRELLO_CLIENT_SECRET` (#112) | Secret | Product Render environment group, by hand. The Trello OAuth 2.0 client's identity ([step 4](#4-trello-the-oauth-20-client)), not one user's. `TRELLO_API_KEY` is no longer used: delete it from the group |
| `TRELLO_TOKEN`, `TRELLO_LIST_ID`, `DROPBOX_REFRESH_TOKEN`, `CALENDAR_TOKEN_FILE`, `*_PROVIDER` | Removed (#111) | Nowhere: the service refuses to start if any is set |
| `STATE_DB_URL` (production) | Secret | Product Render environment group, by hand: the state database's Internal Database URL ([State database](#state-database)) |
| `STATE_DB_URL` (disposable) | Configuration | `product/infra/main.tf`: `memory://`, the in-memory store |
| `PUBLIC_BASE_URL` (#107) | Configuration | `product/infra/main.tf`. Production: `https://<service_name>.onrender.com`, or `public_base_url` in `infra/variables.tf` if Render gave the service another URL. It must match the Clerk OAuth application's redirect URI, `<PUBLIC_BASE_URL>/auth/callback`. Disposable: its own onrender.com URL |
| `CLERK_ISSUER`, `CLERK_CLIENT_ID`, `CLERK_CLIENT_SECRET` (#107) | Secret (the client secret) and the configuration that goes with it | Production: product Render environment group, by hand, all three from the same Clerk OAuth application ([evidence/clerk-setup.md](evidence/clerk-setup.md)). Disposable: placeholders in `product/infra/main.tf`, so it starts; signing in there does not work |
| `CLERK_SECRET_KEY` (#110) | Secret | Production: product Render environment group, by hand: the Backend API secret key (`sk_...`) of the same Clerk instance, from the Clerk dashboard's API keys page. **Add it before deploying this change**, or the service refuses to start. Disposable: a placeholder in `product/infra/main.tf`; deleting an account there deletes the local data and logs `account_delete_clerk_failed` |
| `PRODUCT_SECRETS_ENV_GROUP_ID` | Configuration | GitHub repository variable |
| `RENDER_SERVICE_ID`, `SERVICE_URL` | Configuration | Variables of `product-production` and `product-disposable` |
| `RENDER_API_KEY`, `TF_API_TOKEN`, `RENDER_OWNER_ID` | Secret / configuration | GitHub, as for HW2 |

No credential is in the repository, the image or Terraform state.
(`.dockerignore` excludes every `*.json`, and the disposable check fails if
a credential file is found in the image.) Users' Google tokens are stored
only encrypted, in the state database.

## One-time setup (human only)

Do these in order. Nothing here can be automated: each needs an account
owner or a repository admin.

### 0. Before merging

- [ ] Confirm with course staff that adding product workflows under
      `.github/workflows/` and redeploying the unchanged HW2 service on merge
      is acceptable (brief section 2G). This PR also makes two small,
      backward-compatible edits to HW2 tooling: `scripts/release.py` accepts
      the product environment names, and `scripts/build_image.sh` takes an
      optional build context.

### 1. HCP Terraform

- [ ] In the organization `ospsd-team-4`, create the workspace
      `ospsd-team4-product-render` with the **CLI-driven workflow**.
- [ ] **Settings, General, Execution Mode: Local** (as for HW2).

### 2. Google Calendar OAuth client

Each user connects their own Google Calendar (#113), so there is no shared
token or token file. The service needs one OAuth client to ask for their
consent.

- [ ] In Google Cloud, create a project and enable the **Google Calendar
      API**.
- [ ] Configure the OAuth consent screen with exactly these scopes:
      `openid`, `email` and `https://www.googleapis.com/auth/calendar.events`.
      Add no other scope; never the full `calendar` scope.
- [ ] Create an OAuth client of type **Web application**, separate from the
      client Clerk uses for sign-in. Its authorized redirect URI is
      `<PUBLIC_BASE_URL>/v1/connections/google_calendar/callback`, exactly
      (for the default service, `https://ospsd-team4-product.onrender.com/v1/connections/google_calendar/callback`).
- [ ] Set `GOOGLE_CALENDAR_CLIENT_ID` and `GOOGLE_CALENDAR_CLIENT_SECRET` in
      the product Render environment group (the secrets env group), by hand.
      Never commit them.
- [ ] **Verify the domain.** The service serves a public home page (`GET /`)
      and privacy policy (`GET /privacy`), which Google's branding review
      requires on a verified domain. `onrender.com` is on the public suffix
      list, so verify the service's own host as a **URL-prefix** property:
      1. In [Google Search Console](https://search.google.com/search-console),
         add property, **URL prefix**, `https://ospsd-team4-product.onrender.com/`.
      2. Choose the **HTML tag** method and copy the `content` value of the
         `<meta name="google-site-verification" content="...">` tag (only
         the value, not the tag).
      3. Set it as `google_site_verification` in HCP Terraform (a plain,
         non-secret variable; empty by default) and apply, so Render's
         `GOOGLE_SITE_VERIFICATION` is set. Or set `GOOGLE_SITE_VERIFICATION`
         by hand in the Render dashboard; the next Terraform apply would
         remove it. The value may contain only letters, digits, `-` and `_`
         (up to 128), or the service refuses to start.
      4. Wait for the service to restart, open `https://ospsd-team4-product.onrender.com/`
         and check the tag is in the page source, then click **Verify**.
- [ ] In Google Auth Platform, **Branding**, set:
      - App home page: `https://ospsd-team4-product.onrender.com/`
      - Application privacy policy link: `https://ospsd-team4-product.onrender.com/privacy`
      - Authorized domain: `ospsd-team4-product.onrender.com`
      - App logo: none.
- [ ] **Publish the consent screen: set its publishing status to "In
      production" before launch.** While it is in **Testing**, Google expires
      every refresh token after 7 days, so each user would have to
      reconnect weekly. A user whose grant expired sees 409
      `reconnect_required`.
- [ ] While the consent screen is still in Testing, add every tester's
      Google account as a **test user**; anyone else is refused at Google's
      consent screen.
- [ ] `openid` and `email` are non-sensitive scopes, but
      `https://www.googleapis.com/auth/calendar.events` is a Google
      **sensitive** scope. An app that is "In production" but not yet
      verified by Google shows users an "unverified app" warning and has a
      user cap until Google verifies it. That is acceptable for the course's
      handful of testers.

### 3. Dropbox (the OAuth app)

Each user connects their own Dropbox, so this is the OAuth app they connect
through, not one account's login.

- [ ] In the [Dropbox App Console](https://www.dropbox.com/developers/apps),
      create a **Scoped access** app with **App folder** access. Docs go to
      `Apps/<app name>/` in each user's own Dropbox, so the service can
      never read the rest of it.
- [ ] **Permissions**: tick only `files.content.read` and
      `files.content.write`, and submit. (`account_info.read`, the default
      permission every app has, is used only to show which account is
      connected. The service requests it with the other two: Dropbox
      limits a token to the scopes the authorize URL lists.)
- [ ] **Redirect URIs**: add `<PUBLIC_BASE_URL>/v1/connections/dropbox/callback`
      exactly, for example
      `https://ospsd-team4-product.onrender.com/v1/connections/dropbox/callback`.
- [ ] Put the **App key** and **App secret** in the environment group as
      `DROPBOX_APP_KEY` and `DROPBOX_APP_SECRET` (step 5). Remove
      `DROPBOX_REFRESH_TOKEN` from it if it is there: startup refuses it.
- [ ] Set `DROPBOX_CONNECTOR=ospsd_team4_product.connectors.dropbox:DropboxConnector`
      (or `...:Team1DropboxConnector` for Team 1's package).

No folder is created: each doc is written to `/standup-<YYYY-MM-DD>.md` at
the root of the user's own App Folder, which always exists. (The earlier
"create `/standups`" step is gone.) A user who removes the app in Dropbox,
or whose token Dropbox rejects, gets 409 `reconnect_required` and connects
again.

**`.env` files.** Team 3's package loads a `.env` file when it is imported.
The image excludes every `.env` (`.dockerignore`), and startup checks for the
removed variables (including `DROPBOX_REFRESH_TOKEN`) again after the
connectors are loaded, so a `.env` that sets one stops the service rather
than being used. Do not copy a `.env` into a deployment.

### 4. Trello (the OAuth 2.0 client)

Each user connects their own Trello account and chooses their own list, so
this is the OAuth client they connect through, not one account's key.
Nothing here is confirmed live yet: see
[evidence/trello-oauth.md](evidence/trello-oauth.md).

- [ ] Sign in to Trello with the account that owns the workspace. In the
      [apps admin](https://trello.com/apps/admin) (Power-Ups are now called
      apps), create an app (any name, for example FocusDay) in that
      workspace. You must be an admin of the app. Trello's client configuration page says
      Power-Up OAuth 2.0 clients are limited to members of the Power-Up's
      workspace: demo users must be members of it.
- [ ] Open the app's **OAuth 2.0** tab and set **Client security type** to
      **Confidential** (the default, Public, has no secret).
- [ ] **Callback URL**: add `<PUBLIC_BASE_URL>/v1/connections/trello/callback`
      exactly, for example
      `https://ospsd-team4-product.onrender.com/v1/connections/trello/callback`.
      For local runs also add
      `http://127.0.0.1:8000/v1/connections/trello/callback`: Trello
      accepts it (live check (d)), so no tunnel is needed.
- [ ] **Scopes**: tick only **Read boards** (`read:board:trello`) and
      **Write boards** (`write:board:trello`, for deleting completed cards),
      then **Save**. `offline_access` is not in the table: the service requests
      it in the authorize URL. `read:member:trello` is not needed (live
      check (f)).
- [ ] Put the **client ID** and **client secret** in the environment group
      as `TRELLO_CLIENT_ID` and `TRELLO_CLIENT_SECRET` (step 5). Remove
      `TRELLO_API_KEY`, `TRELLO_TOKEN` and `TRELLO_LIST_ID` from it: startup
      refuses the last two.
- [ ] Set `TRELLO_CONNECTOR=ospsd_team4_product.connectors.trello:TrelloConnector`
      (already in `product/infra/main.tf`).

No shared list is configured. After connecting, each user lists their boards
(`GET /v1/connections/trello/lists`) and picks the list to plan from
(`PUT /v1/connections/trello/settings`); until they do, focus-day,
issue-status and progress answer 412 `precondition_failed` on `list_id`.

### 5. Render environment group

- [ ] **Dashboard, Environment Groups, New**: `ospsd-team4-product-secrets`.
- [ ] Add `TOKEN_ENCRYPTION_KEYS` (product README, "Configuration", for how
      to generate one) and the app credentials `TRELLO_CLIENT_ID` and
      `TRELLO_CLIENT_SECRET` (the Trello OAuth client, step 4),
      `DROPBOX_APP_KEY` and `DROPBOX_APP_SECRET` (the Dropbox OAuth app,
      step 3). Never add `TRELLO_TOKEN`, `TRELLO_LIST_ID`,
      `DROPBOX_REFRESH_TOKEN` or `CALENDAR_TOKEN_FILE`: since #111 the
      service refuses to start with any of them set. `TRELLO_API_KEY` is no
      longer used (#112).
- [ ] Add `GOOGLE_CALENDAR_CLIENT_ID` and `GOOGLE_CALENDAR_CLIENT_SECRET`
      from the Web application OAuth client of
      [step 2](#2-google-calendar-oauth-client).
- [ ] Create the state database and add `STATE_DB_URL`
      ([State database](#state-database), steps 1 and 2).
- [ ] Note the group's `evg-...` ID.

### 6. GitHub (repository admin)

- [ ] Repository variable `PRODUCT_SECRETS_ENV_GROUP_ID` = the `evg-...` ID.
      The repository secrets `RENDER_API_KEY`, `TF_API_TOKEN` and variable
      `RENDER_OWNER_ID` used by HW2 pull request plans are reused.
- [ ] Environment `product-production`: deployment branches `main` only, no
      required reviewers. Secret `RENDER_API_KEY`; variable `RENDER_OWNER_ID`.
- [ ] Environment `product-disposable`: no branch restriction, no reviewers.
      Secret `RENDER_API_KEY`; variable `RENDER_OWNER_ID`.
- [ ] Environment `product-infrastructure`: required reviewers, deployment
      branches `main`. Secrets `RENDER_API_KEY`, `TF_API_TOKEN`; variable
      `RENDER_OWNER_ID`.

### 7. Bootstrap (first deploy)

The service needs an image that exists, and the release needs the service's
ID: the first release therefore stops after pushing the image.

1. [ ] **Merge the PR.** `Release (product)` runs `ci` and `build` (the image
   is pushed and checked), then `deploy` fails on purpose: "The
   product-production environment is missing: RENDER_SERVICE_ID SERVICE_URL".
   Copy the digest from the run summary's **Artifact** table.
2. [ ] **Make the package public**: GitHub, your profile, Packages,
   `ospsd-team4-product`, Package settings, Change visibility, Public. Check
   from a logged-out Docker:
   `docker logout ghcr.io && docker pull ghcr.io/tyler-arciniaga/ospsd-team4-product@<digest>`.
3. [ ] **Apply.** Actions, **Terraform apply (product)**, Run workflow on
   `main`, with `bootstrap_image_digest` = that digest and `disposable`
   ticked if you want the disposable service. Read the plan first (posted on
   the PR by **Terraform plan (product)**): it must only **create**
   `render_web_service.product`, the link, and optionally the disposable
   service. Nothing of HW2 appears in it.
4. [ ] **Variables.** Copy the **Services** table from the apply run into
   `RENDER_SERVICE_ID` and `SERVICE_URL` of `product-production` (and
   `product-disposable`).
5. [ ] **First release.** Re-run the failed jobs of step 1's run. Expected:
   `deploy` goes live, `/readyz` reports the commit, `smoke` passes,
   `record` records `success`.
6. [ ] **Idempotency.** Run the apply again with nothing filled in: both plans
   show *No changes*.
7. [ ] **Disposable** (if created): Actions, **Release (product)**, target
   `disposable`. The smoke check runs as for production.

If step 5's deploy ends as `update_failed`, read the service log on Render:
a `startup_config_invalid` line names the variable at fault (never its
value), e.g. `TRELLO_TOKEN is set`, `Missing required configuration:
TOKEN_ENCRYPTION_KEYS` or `Missing required configuration:
GOOGLE_CALENDAR_CLIENT_ID` (add it from
[step 2](#2-google-calendar-oauth-client)).

**Upgrading a deployment from before #111.** The release with per-user
connections refuses to start while the old variables are set. Before
re-running it: in the environment group, add `TOKEN_ENCRYPTION_KEYS` and
delete `TRELLO_TOKEN`, `TRELLO_LIST_ID` and `DROPBOX_REFRESH_TOKEN` (the
`google-calendar-token.json` secret file may be deleted too); then run
**Terraform apply (product)**, which replaces the `*_PROVIDER` and
`CALENDAR_TOKEN_FILE` service variables with the `*_CONNECTOR` ones.
Since #113 production also needs `GOOGLE_CALENDAR_CLIENT_ID` and
`GOOGLE_CALENDAR_CLIENT_SECRET` in the environment group.

**Changing an existing service's variables (free plan).** Terraform can
create a free Render service but not update one: provider 1.9.1 sends
`maintenance_mode` on every update, and Render refuses it for free plans
("maintenance mode can only be configured for non-free tier services",
[render-oss/terraform-provider-render#80](https://github.com/render-oss/terraform-provider-render/issues/80)).
Image changes are unaffected (releases deploy through the Render API). To
change a variable Terraform sets on an existing service:

1. Set it by hand on the service's **Environment** page in Render (the
   service restarts on the same image) and check `/readyz`.
2. Make the same change in `product/infra/main.tf` in a PR, so the next plan
   shows no change to that service. A plan that would update
   `render_web_service.product` fails at apply.

## Level 4.1 one-time setup

What a human must have done before the Level 4.1 launch (#119): the
accounts and secrets that per-user sign-in and connections need, in one
checklist. It adds nothing to steps 1 to 7 above. It says which of them
Level 4.1 depends on and what differs from a single-developer deployment.
The grader prerequisites it leads to (Google Calendar and Trello for
accounts outside the team) are hand-tested in #158.

### Clerk: the development instance, on purpose

- [ ] **Launch on the Clerk development instance** created for the spike
      ([evidence/clerk-setup.md](evidence/clerk-setup.md)): Google as the
      only sign-in method, one OAuth application (`focus-day`, a
      **confidential** client, scopes `openid email profile`) and the
      redirect URI `<PUBLIC_BASE_URL>/auth/callback` registered exactly.
- [ ] Set `CLERK_ISSUER`, `CLERK_CLIENT_ID`, `CLERK_CLIENT_SECRET` and
      `CLERK_SECRET_KEY` in the Render environment group, by hand, all four
      from this one instance. The secret key is the instance's Backend API
      key (`sk_...`); the service uses it only to delete a Clerk user when
      an account is deleted.

**Why not a Clerk production instance.** A Clerk production instance needs
a domain the team owns, so that Clerk's DNS records can be added to it, and
an `onrender.com` URL cannot hold them. That means buying a domain, adding
`api.<domain>` as a Render custom domain and waiting for DNS, which can take
up to 48 hours. The team decided on 2026-11-29 not to buy a domain, so the
launch stays on the development instance. The cost is a known limitation
([DESIGN.md, "Clerk development instance in production"](DESIGN.md#known-limitations-and-future-work)).
If a domain is bought later: create the production instance, repeat the
Clerk steps above on it, replace the four `CLERK_*` values and sign in
again. A user's Clerk `sub` differs between instances, so every existing
user would be a new user, without the old plans and connections.

### Google sign-in through Clerk

- [ ] Google sign-in is configured in Clerk, not in this service: User &
      authentication, Google enabled and every other method off
      ([evidence/clerk-setup.md](evidence/clerk-setup.md), step 2). On a
      development instance Clerk supplies the Google OAuth credentials;
      using our own Google OAuth client inside Clerk is required only for a
      production instance, so it is not part of this launch. It is separate
      from the Google Calendar client below, which is the service's own.

### Google Calendar

- [ ] Do [step 2](#2-google-calendar-oauth-client): the **Web application**
      OAuth client with only `openid`, `email` and
      `https://www.googleapis.com/auth/calendar.events`.
- [ ] **Set the consent screen to "In production" before launch.** In
      **Testing**, Google expires every refresh token after 7 days, so each
      user would reconnect weekly (409 `reconnect_required`).
- [ ] While it is still in Testing, add the five testers, the demo users
      and the graders as **test users**, and date the 7-day limit in
      [DESIGN.md](DESIGN.md#known-limitations-and-future-work).
- [ ] Record the consent screen's status and the date in
      [DESIGN.md](DESIGN.md#known-limitations-and-future-work) (done: "In
      production", unverified, since 2026-12-01).

### Trello and Dropbox

- [ ] Trello: do [step 4](#4-trello-the-oauth-20-client), the OAuth 2.0
      client (#112). It requests `write:board:trello` as well as
      `read:board:trello`. That is an accepted exception to least
      privilege: deleting a completed card needs it
      ([evidence/trello-oauth.md](evidence/trello-oauth.md), "Writes need
      `write:board:trello`"). Every demo user and every grader must be able
      to connect: the app only accepts members of the Trello workspace
      that owns it, so add them (checked in #158).
- [ ] Dropbox: do [step 3](#3-dropbox-the-oauth-app), the **Scoped access**,
      **App folder** app (#114), with only `files.content.read` and
      `files.content.write`.

### Secrets in the Render environment group

Every new secret is entered **by hand** in the Render environment group
`ospsd-team4-product-secrets` ([step 5](#5-render-environment-group)). None
goes in the repository, an issue, a chat or Terraform state.

| Secret | From |
| --- | --- |
| `CLERK_ISSUER`, `CLERK_CLIENT_ID`, `CLERK_CLIENT_SECRET`, `CLERK_SECRET_KEY` | The Clerk development instance |
| `GOOGLE_CALENDAR_CLIENT_ID`, `GOOGLE_CALENDAR_CLIENT_SECRET` | The Google Calendar Web client |
| `TRELLO_CLIENT_ID`, `TRELLO_CLIENT_SECRET` | The Trello OAuth 2.0 client |
| `DROPBOX_APP_KEY`, `DROPBOX_APP_SECRET` | The Dropbox app |
| `TOKEN_ENCRYPTION_KEYS` | Generated, below |
| `STATE_DB_URL` | The state database ([State database](#state-database)) |

- [ ] **Generate `TOKEN_ENCRYPTION_KEYS`** once, on a machine you trust:

  ```sh
  python -c "import base64,os;print('1:'+base64.b64encode(os.urandom(32)).decode())"
  ```

  The output is `<version>:<base64 of 32 bytes>`. Paste it into the
  environment group and into the team's password manager, and **store it
  nowhere else**: not in the repository, a chat, an issue or a shell
  history you share. If it is lost, every stored provider token is
  unreadable and every user reconnects. To rotate, put the new key first
  (`2:<new>,1:<old>`: the first encrypts, all decrypt) and re-encrypt the
  rows with `scripts/rotate_token_key.py` before removing the old one
  (product README, "Configuration").

### Remove the legacy single-account credentials

Since #111 the service refuses to start if any of these is set, so a
developer's account is never used for a user.

- [ ] Delete `TRELLO_TOKEN`, `TRELLO_LIST_ID`, `DROPBOX_REFRESH_TOKEN` and
      the calendar secret file (`google-calendar-token.json`, which
      `CALENDAR_TOKEN_FILE` named) from the environment group. Delete
      `TRELLO_API_KEY` too: it is no longer used (#112).
- [ ] Check that the service has no `*_PROVIDER` or `CALENDAR_TOKEN_FILE`
      variable (`product/infra/main.tf` sets the `*_CONNECTOR` ones) and
      that no `.env` was copied into the image.
- [ ] After the next deploy, the service log has no `startup_config_invalid`
      line.

### The release smoke check in production

`scripts/smoke_check.py` runs after each deploy and, **in production, runs
without a user's session**. The mode used needs no credential:

1. `/healthz`, then `/readyz` ready and reporting the deployed commit.
2. Signed-out `POST /v1/focus-day`, `GET /v1/connections` and `GET /v1/me`
   must each answer 401 `unauthenticated`, before any provider is called.

The script can also run signed in. With a smoke user's access token in
`SMOKE_ACCESS_TOKEN`, `GET /v1/me` must be 200, a focus-day proposal 200 or
409 `reconnect_required`, and a request naming `user_id` 422. But
`release-product.yml` does not set that variable, so the release does not
run those checks. An access token lasts one hour, so a stored one would be
stale by the next release; a signed-in release check would need a smoke
user's refresh token kept as a release secret and a step that refreshes it,
which the team has not built. Signed-in behaviour is checked in CI by the
security suite (`tests/security`) and by hand on the deployed service
(#158).

### Check the setup

- [ ] `cd product && uv run pytest tests/security -v` passes with
      `TEST_STATE_DB_URL` set (README, "Code Checks and Tests").
- [ ] Hand-test the deployed service and the TUI (#158).
      [evidence/level4-1-verification.md](evidence/level4-1-verification.md)
      maps every Level 4.1 check to its test.

## State database

Approved plans, remaining work and the completion log live in one Postgres
database that every instance of the service shares
([DESIGN.md, State store](DESIGN.md#state-store)). It is created by hand,
not by Terraform: a Terraform-managed database would put its password in
Terraform state. The service creates and migrates its own tables on
startup (`src/ospsd_team4_product/schema.py`), so the database only has
to exist. Rolling back a release does not undo a migration: the older
release runs on the newer tables, which is why migrations stay additive.

1. [ ] **Create it.** Render dashboard, **New**, **Postgres**:
   - Name `ospsd-team4-product-state`, database `focus_day`, user
     `focus_day` (any names work; they end up in the URL).
   - Region **Virginia (US East)**, the service's region
     (`product/infra/variables.tf`). The service reaches it over Render's
     private network only if both are in the same region.
   - Instance type **Free**, PostgreSQL version 17 (CI and
     `docker-compose.yml` use 17).

   A workspace may have only one free database at a time. If the workspace
   already has one, delete it first or choose a paid type.
2. [ ] **Give the service its URL.** On the database's page, **Connect**,
   copy the **Internal Database URL** (`postgresql://focus_day:...@dpg-...-a/focus_day`;
   no `.render.com` host). Add it to the environment group
   `ospsd-team4-product-secrets` as `STATE_DB_URL`. Do not use the External
   URL: it goes over the internet and is not needed.
3. [ ] **Check it.** After the next deploy, the service log has no
   `startup_config_invalid` line (startup refuses an unreachable database),
   and a signed-in `POST /v1/focus-day` confirm then ends with
   `{"name": "save_plan", "status": "ok", ...}`.

**Order for an existing deployment.** The release that adds the store (#85)
refuses to start without `STATE_DB_URL`. Do steps 1 and 2 **before** merging
it: the running, older image ignores the extra variable, so adding it first
is safe. If the release went out first, `deploy` fails with
`Missing required configuration: STATE_DB_URL` in the log and the previous
deploy keeps serving; do steps 1 and 2, then re-run the failed release.

**Renewal.** Render's free databases expire 30 days after creation and are
deleted 14 days after that unless upgraded ([Render: Deploy for
Free](https://render.com/docs/free)). Before the expiry date shown on the
database's page, either upgrade it to a paid type (keeps the data) or
create a new free one and replace `STATE_DB_URL` (loses every saved plan,
remaining share and log entry; the service recreates the empty tables).
While the database is down or expired, a running service fails each request
at the `save_plan` step (500, `retryable`), and a new deploy or restart
cannot start (`Cannot connect to state database`), so Render keeps the
previous deploy serving.

**Rollback.** Rolling back to a release from before #85 leaves the
database untouched; that release ignores `STATE_DB_URL` and saves nothing.
Rolling forward again resumes saving. No migration is involved: the tables
are only ever created, never altered.

## Verify locally

```sh
cd product
uv run pytest                                  # includes the smoke-check tests
# The state store tests need a Postgres to wipe (README.md, Checks):
TEST_STATE_DB_URL=postgresql://focus_day:focus_day@localhost:55432/focus_day_test uv run pytest
cd .. && product/scripts/disposable_env.sh     # build the image and check it (starts its own Postgres)
cd product/infra && terraform init -backend=false && terraform validate && terraform test
```

## Roll back

`uv run python -m scripts.release known-good --repo Tyler-Arciniaga/OSPSD-Team-4 --environment product-production`
(from the repository root, with a `GITHUB_TOKEN`) prints the last successful
release. Then **Release (product)**, Run workflow on `main`, target
`production`, with that `commit` and `digest`. The rollback is refused unless
that pair was recorded as a success. A rollback does not undo calendar events
or docs a faulty release created.

## Tear down

- Disposable service: run the apply with `disposable` unticked.
- Product service: `terraform destroy` from `product/infra` (logged in with
  `terraform login`, `RENDER_API_KEY` and `RENDER_OWNER_ID` exported), or
  delete it in the Render dashboard and then remove it from state. There is
  no destroy workflow for the product.
- By hand: the environment group, the state database
  (`ospsd-team4-product-state`; deleting it deletes every saved plan), the
  GitHub environments and variable, the HCP workspace, the Google OAuth
  client, the Dropbox app.

## State database

Release notes for #109 (identity from the session on every operation).
This is a **breaking** change:

- **Migration 6 discards all existing plans, remaining work and progress
  log entries.** The four state tables (`approved_plans`, `plan_blocks`,
  `remaining_work`, `progress_log`) were keyed by a client-supplied
  `assignee` string, so no row can be attributed to a user. Startup drops
  them and creates the `user_id`-keyed tables, once, under the advisory lock
  (several instances starting together are safe). It cannot be undone:
  rolling back the code does not bring the rows back, and the previous
  release cannot run on the new tables. Take a database backup first if the
  data matters, and tell users to book their days again.
- `POST /v1/focus-day` and `POST /v1/progress` no longer accept `assignee`
  (422), and every operation needs a signed-in session (401 otherwise).
- Each write now holds one extra database connection for its duration (the
  per-user write lock), in addition to the pool of 5.
- The release smoke check signs in only if `SMOKE_ACCESS_TOKEN` is set (how a
  live token is provisioned is not automated: see [Level 4.1 one-time setup,
  the release smoke check](#the-release-smoke-check-in-production));
  without it only the signed-out and readiness checks run, which is what
  production runs.

## Deploy the planning agent

The TUI uses a second Render web service for natural-language questions. It runs
the same image digest as the production product API with a different ASGI app.
Its only secret is the Gemini API key. The product API handles Clerk sign-in
and receives the signed-in user's session token from the agent.

1. Merge these changes and let the normal production release finish once before
   enabling the agent. Terraform bootstraps new services from a released digest.
   Use a digest built with this version of the Dockerfile and agent health routes.
2. Create a dedicated Render environment group containing `GEMINI_API_KEY`.
   Set the **GitHub repository variable** `PRODUCT_AGENT_ENV_GROUP_ID` to its
   group ID. Keep this variable set while the agent is provisioned. Clearing
   it causes Terraform to propose removing the agent on the next apply.
3. Run the product Terraform apply workflow with the team's usual settings.
   Use the agent ID and URL from its summary to set `AGENT_SERVICE_ID` and
   `AGENT_SERVICE_URL` in the **product-production GitHub environment**.
4. Run the production product release workflow. It deploys the selected image
   to both services, checks the agent's configuration and commit at `/readyz`,
   and verifies that a signed-out conversation request returns 401. These
   checks make no model calls. Disposable releases deploy only the product API.
5. From `product/`, run the TUI, substituting the two deployed URLs:

   ```sh
   uv run --project tui --locked focus-day --api-url "$PRODUCT_URL" --agent-url "$AGENT_URL"
   ```

   Sign in and ask about a known issue to verify the full agent path. For the
   booking smoke test, review and approve a test plan, then check the calendar
   and standup document. Use a test account with the required providers linked.

The agent also reads `AGENT_MAX_CONCURRENT_RUNS` (default 3, at least 1), the
number of agent runs one instance handles at the same time. When all slots are
taken, a new `POST /v1/agent/messages` gets 429 `agent_busy` at once with
`Retry-After-Sec`, and nothing is changed ([ERRORS.md](ERRORS.md#agent_busy)). The
cap is per instance. It is enough because the agent runs on 1 instance
([LAUNCH.md](LAUNCH.md#5-the-tightest-constraint-and-the-code-that-enforces-it)).
The Terraform does not set it, so the default applies.

If the agent deploy fails after the product deploy succeeds, the release fails
with the product already updated. Retry the release after correcting the error
or roll back both services to a successful agent-compatible digest. Digests
from before the agent startup support can still run the product alone.

### Operate the agent kill switch

From `product/`, set `STATE_DB_URL` securely to the shared PostgreSQL
database used by the deployed product. Use the database role authorized
to access `agent_controls`. Deploy the compatible product version so
migration 9 has run before operating the controls. The script opens the
existing state store, which applies pending migrations at startup.
Focus Day proposals from an older release require a fresh preview after
deployment because their approval hashes lack the exact calendar titles.

```sh
uv run python scripts/agent_switch.py --list
uv run python scripts/agent_switch.py --disable agent --reason "Maintenance"
uv run python scripts/agent_switch.py --enable agent
uv run python scripts/agent_switch.py --disable propose_progress --reason "Investigating progress"
uv run python scripts/agent_switch.py --enable propose_progress
```

The same commands accept `get_issue_status` and `propose_focus_day`. Inspect
the effective flags with `--list` before and after changing a control. Global
disable returns 503 from the agent and product agent-context routes. Tool
disable blocks that agent tool and confirmation of its pending proposals.
Manual product workflows remain available. The next check observes a change
without a restart. Check affected records for any operation already admitted
before re-enabling. Pending approvals still expire normally. The switch
does not revoke the user's session token or cancel an admitted operation.

## Releasing the TUI

The service above deploys on every merge to `main`. The TUI (`focus-day`)
does not: users install a numbered release and update it themselves.
`.github/workflows/release-tui.yml` builds and publishes one when a tag
`focus-day-vX.Y.Z` is pushed. Install instructions for users are in
[INSTALL.md](INSTALL.md) and [tui/README.md](../tui/README.md#installation).

### Compatibility policy

**All product and agent API changes stay backwards compatible with every
released TUI version**, because a merge changes the deployed service at once
but changes no installed TUI. A change that cannot be compatible must be
marked **Breaking** in [tui/CHANGELOG.md](../tui/CHANGELOG.md) and in the
release notes, with the minimum TUI version that works. Prefer adding
fields and endpoints, and removing one only after the TUI versions that use
it are no longer supported.

### Cut a release

1. On a branch, set `version` in `product/tui/pyproject.toml` (SemVer),
   run `uv lock` in `product/tui`, and add a `## [X.Y.Z] - YYYY-MM-DD`
   section to `product/tui/CHANGELOG.md` (move the `Unreleased` entries into
   it, and update the link references at the bottom). Merge it after
   the usual checks.
2. The release coordinator picks the exact commit on `main`, then pushes an
   annotated tag (AGENTS.md, Release workflow):

   ```sh
   git tag -a focus-day-vX.Y.Z -m "focus-day X.Y.Z" <commit>
   git push origin focus-day-vX.Y.Z
   ```

3. Watch **Actions, Release (TUI)**. It fails at `resolve` if the tag differs
   from `pyproject.toml` or the changelog has no section for it. Then it
   runs the product checks, builds the four binaries, publishes the GitHub
   Release (changelog section as notes, `SHA256SUMS`, provenance
   attestations), publishes to PyPI, and pushes the Homebrew formula and
   Scoop manifest. Nobody edits those by hand.
4. Another teammate checks the release from a clean machine (below).

Tags are never moved or reused. To correct a release, publish a new version.
If a package job fails after the GitHub Release exists, fix the cause and run
the failed job again; do not re-tag.

### One-time setup (human only)

The workflow cannot create these. Do them before the first tag:

1. **PyPI name.** Confirm `focus-day-tui` is free on <https://pypi.org>. If
   it is taken, rename `name` in `product/tui/pyproject.toml` (and the
   `--copy-metadata`, `version()` and `pypi` environment URL that use it) and
   the install commands in the docs.
2. **PyPI Trusted Publisher.** On PyPI, add a *pending* publisher for the
   project: owner `Tyler-Arciniaga`, repository `OSPSD-Team-4`, workflow
   `release-tui.yml`, environment `pypi`
   (<https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/>).
3. **GitHub environment.** Create the environment `pypi` in this repository
   (Settings, Environments). Optionally require a reviewer.
4. **Tap and bucket repositories.** Create the public repositories
   `Tyler-Arciniaga/homebrew-tap` and `Tyler-Arciniaga/scoop-bucket`, each
   with an initial commit on its default branch (an empty README is enough).
5. **`PACKAGING_REPO_TOKEN`.** Create a fine-grained personal access token
   limited to those two repositories with **Contents: Read and write**, and
   add it as the repository secret `PACKAGING_REPO_TOKEN`. The `homebrew`
   and `scoop` jobs fail at checkout if it is missing or expired.

### Verify a release on a clean machine

For each of Windows, macOS and Linux, a teammate who did not cut the release
follows only [INSTALL.md](INSTALL.md) on a machine (or VM) without the
repository or developer tools: install, verify the checksum, handle the
first-run warning, run `focus-day --version`, and sign in. Record the OS,
version, method and result as evidence in
`product/docs/evidence/tui-install-<version>.md`. Also check one install by
each of Homebrew, Scoop and `uv tool install`.
