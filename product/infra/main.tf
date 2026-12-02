locals {
  # Set by hand in the environment group named by var.secrets_env_group_id,
  # so their values never reach Terraform state. The service refuses to start
  # without TOKEN_ENCRYPTION_KEYS, if the Google Calendar connector's client
  # ID or secret is missing, or if STATE_DB_URL is unset or its database
  # cannot be reached.
  #
  # GOOGLE_CALENDAR_CLIENT_ID and GOOGLE_CALENDAR_CLIENT_SECRET are the Web
  # application OAuth client each user connects their own Google Calendar
  # through (#113). It is separate from the client Clerk signs users in with
  # (product/docs/DEPLOYMENT.md, "Google Calendar").
  #
  # Since per-user connections (#111) it also refuses to start if any old
  # shared developer credential (TRELLO_TOKEN, TRELLO_LIST_ID,
  # CALENDAR_TOKEN_FILE, DROPBOX_REFRESH_TOKEN) or old *_PROVIDER variable is
  # set, so none of them may be here or in the environment group.
  # TRELLO_API_KEY and the Dropbox app key and secret identify our apps, not
  # a user; the real connectors (#112, #114) will use them.
  #
  # TOKEN_ENCRYPTION_KEYS encrypts users' provider tokens at rest
  # (product/README.md, "Configuration"). Losing it means every user must
  # reconnect.
  #
  # The three Clerk values come from one Clerk OAuth application
  # (docs/evidence/clerk-setup.md), so they are kept together here even
  # though only CLERK_CLIENT_SECRET is secret. CLERK_SECRET_KEY is the same
  # instance's Backend API secret key, used to delete a Clerk user when an
  # account is deleted (#110). The service refuses to start without any of
  # them.
  #
  # STATE_DB_URL is the Internal Database URL of the state database
  # (product/docs/DEPLOYMENT.md, "State database"). The database is created
  # by hand, not here, because a Terraform-managed database would put its
  # password in Terraform state.
  # This service's own public URL: Clerk redirects to <it>/auth/callback, so
  # it must match the OAuth application's redirect URI exactly.
  production_url = coalesce(var.public_base_url, "https://${var.service_name}.onrender.com")
  disposable_url = "https://${var.service_name}-disposable.onrender.com"

  secret_names = {
    env_vars = [
      "TRELLO_CLIENT_ID",
      "TRELLO_CLIENT_SECRET",
      "DROPBOX_APP_KEY",
      "DROPBOX_APP_SECRET",
      "TOKEN_ENCRYPTION_KEYS",
      "STATE_DB_URL",
      "CLERK_ISSUER",
      "CLERK_CLIENT_ID",
      "CLERK_CLIENT_SECRET",
      "CLERK_SECRET_KEY",
      "GOOGLE_CALENDAR_CLIENT_ID",
      "GOOGLE_CALENDAR_CLIENT_SECRET",
    ]
    secret_files = []
  }

  # Each provider's fake connector (#111). The disposable service uses all
  # three. Production replaces each with the real connector as it lands
  # (#112 Trello, #113 Google Calendar, #114 Dropbox).
  fake_connectors = {
    TRELLO_CONNECTOR          = { value = "ospsd_team4_product.fakes.connectors:FakeTrelloConnector" }
    GOOGLE_CALENDAR_CONNECTOR = { value = "ospsd_team4_product.fakes.connectors:FakeGoogleCalendarConnector" }
    DROPBOX_CONNECTOR         = { value = "ospsd_team4_product.fakes.connectors:FakeDropboxConnector" }
  }

  # Configuration only, no secrets. The provider replaces a service's whole
  # variable list on each change, so every service variable is declared here.
  production_env_vars = merge(local.fake_connectors, {
    TRELLO_CONNECTOR          = { value = "ospsd_team4_product.connectors.trello:TrelloConnector" }
    GOOGLE_CALENDAR_CONNECTOR = { value = "ospsd_team4_product.connectors.google_calendar:from_env" }
    DROPBOX_CONNECTOR         = { value = "ospsd_team4_product.connectors.dropbox:DropboxConnector" }
    DEFAULT_TIMEZONE          = { value = var.default_timezone }
    PUBLIC_BASE_URL           = { value = local.production_url }
    },
    # Only when set: the home page's Search Console meta tag (not a secret).
    var.google_site_verification == "" ? {} : {
      GOOGLE_SITE_VERIFICATION = { value = var.google_site_verification }
  })

  # The disposable service uses only the fake connectors. It needs no
  # credentials and is not linked to the secrets. Its state store is in
  # memory (STATE_DB_URL=memory://): Render allows one free database per
  # workspace, and that one is production's.
  disposable_env_vars = merge(local.fake_connectors, {
    STATE_DB_URL     = { value = "memory://" }
    DEFAULT_TIMEZONE = { value = var.default_timezone }
    # A throwaway key, not a secret: the disposable service holds no real
    # tokens and loses everything when it restarts.
    TOKEN_ENCRYPTION_KEYS = { value = "1:ZGlzcG9zYWJsZS1vbmx5LXRva2VuLWtleS0wMDAwMDA=" }
    # Placeholders, so the service starts (it checks only their format).
    # Signing in on the disposable service does not work: it has no Clerk
    # application, and the placeholder is not a credential.
    PUBLIC_BASE_URL     = { value = local.disposable_url }
    CLERK_ISSUER        = { value = "https://disposable-placeholder.clerk.accounts.dev" }
    CLERK_CLIENT_ID     = { value = "disposable-placeholder" }
    CLERK_CLIENT_SECRET = { value = "disposable-placeholder-not-a-secret" }
    CLERK_SECRET_KEY    = { value = "disposable-placeholder-not-a-secret" }
  })
}

# The product service, running the image the product release workflow built.
resource "render_web_service" "product" {
  name   = var.service_name
  plan   = "free"
  region = var.region

  # num_instances is left unset, as for HW2: provider 1.9.1 would call
  # Render's scale endpoint on every update, which the free plan refuses.

  # Liveness only: a partner outage must not make Render restart the service.
  health_check_path = "/healthz"

  # Pinned by digest. Terraform sets it only when it creates the service;
  # releases change it afterwards (scripts/release.py deploy).
  runtime_source = {
    image = {
      image_url = var.image_repo
      digest    = var.bootstrap_image_digest
    }
  }

  env_vars = local.production_env_vars

  lifecycle {
    ignore_changes = [runtime_source.image.digest]
  }
}

# A second service for checking a release, or demonstrating a faulty one and
# a rollback, without touching production or any real account. Off by
# default; the product release workflow deploys to it when target is set to disposable.
resource "render_web_service" "disposable" {
  count = var.disposable_enabled ? 1 : 0

  name              = "${var.service_name}-disposable"
  plan              = "free"
  region            = var.region
  health_check_path = "/healthz"

  runtime_source = {
    image = {
      image_url = var.image_repo
      digest    = var.bootstrap_image_digest
    }
  }

  env_vars = local.disposable_env_vars

  lifecycle {
    ignore_changes = [runtime_source.image.digest]
  }
}

# Gives production (only) the secrets in the hand-made environment group. This resource's state holds only IDs.
resource "render_env_group_link" "secrets" {
  env_group_id = var.secrets_env_group_id
  service_ids  = [render_web_service.product.id]
}
