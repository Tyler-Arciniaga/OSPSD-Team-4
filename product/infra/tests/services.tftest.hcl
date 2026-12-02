# How the product configuration pins images and wires providers, checked with
# a mock Render provider: no credentials, network or real services.
#
#   cd product/infra && terraform init -backend=false && terraform test

mock_provider "render" {}

variables {
  bootstrap_image_digest = "sha256:1111111111111111111111111111111111111111111111111111111111111111"
  secrets_env_group_id   = "evg-test0000000000000000"

  # Not a module variable: the test's own list. Startup refuses any of these
  # since per-user connections (#111): product/src/ospsd_team4_product/config.py.
  refused_variables = [
    "TRACKER_PROVIDER", "CALENDAR_PROVIDER", "STORAGE_PROVIDER",
    "TRELLO_TOKEN", "TRELLO_LIST_ID", "CALENDAR_TOKEN_FILE", "DROPBOX_REFRESH_TOKEN",
  ]
}

run "production_starts_on_the_bootstrap_digest_with_the_connectors" {
  assert {
    condition     = render_web_service.product.runtime_source.image.digest == var.bootstrap_image_digest
    error_message = "The service must start on the bootstrap digest."
  }
  assert {
    condition     = render_web_service.product.runtime_source.image.image_url == "ghcr.io/tyler-arciniaga/ospsd-team4-product"
    error_message = "The service must run images from the product repository."
  }
  assert {
    condition = alltrue([
      for name in ["TRELLO_CONNECTOR", "GOOGLE_CALENDAR_CONNECTOR", "DROPBOX_CONNECTOR"] :
      contains(keys(render_web_service.product.env_vars), name)
    ])
    error_message = "Production must set every *_CONNECTOR variable, or it refuses to start."
  }
  assert {
    condition     = render_web_service.product.env_vars["GOOGLE_CALENDAR_CONNECTOR"].value == "ospsd_team4_product.connectors.google_calendar:from_env"
    error_message = "Production must use the per-user Google Calendar connector."
  }
  assert {
    condition     = render_web_service.product.env_vars["DROPBOX_CONNECTOR"].value == "ospsd_team4_product.connectors.dropbox:DropboxConnector"
    error_message = "Production must use the per-user Dropbox connector (Team 3's package)."
  }
  assert {
    condition = alltrue([
      for name in ["DROPBOX_APP_KEY", "DROPBOX_APP_SECRET"] :
      contains(output.required_secrets.env_vars, name) && !contains(keys(render_web_service.product.env_vars), name)
    ])
    error_message = "The Dropbox app's key and secret must come from the env group, set by hand, never from Terraform."
  }
  assert {
    condition = alltrue([
      for name in var.refused_variables :
      !contains(keys(render_web_service.product.env_vars), name) && !contains(output.required_secrets.env_vars, name)
    ])
    error_message = "Production refuses to start with an old provider variable or shared credential set."
  }
  assert {
    condition     = render_web_service.product.env_vars["TRELLO_CONNECTOR"].value == "ospsd_team4_product.connectors.trello:TrelloConnector"
    error_message = "Production must use the Trello connector (OAuth 2.0, per user)."
  }
  assert {
    condition = alltrue([
      for name in ["TRELLO_CLIENT_ID", "TRELLO_CLIENT_SECRET"] :
      contains(output.required_secrets.env_vars, name) && !contains(keys(render_web_service.product.env_vars), name)
    ])
    error_message = "The Trello OAuth client's id and secret must come from the env group, set by hand, never from Terraform."
  }
  assert {
    condition     = !contains(output.required_secrets.env_vars, "TRELLO_API_KEY") && !contains(keys(render_web_service.product.env_vars), "TRELLO_API_KEY")
    error_message = "TRELLO_API_KEY is no longer used (#112): the OAuth 2.0 client replaces it."
  }
  assert {
    condition     = contains(output.required_secrets.env_vars, "TOKEN_ENCRYPTION_KEYS") && !contains(keys(render_web_service.product.env_vars), "TOKEN_ENCRYPTION_KEYS")
    error_message = "Production's TOKEN_ENCRYPTION_KEYS must come from the env group, set by hand, never from Terraform."
  }
  assert {
    condition = alltrue([
      for name in ["GOOGLE_CALENDAR_CLIENT_ID", "GOOGLE_CALENDAR_CLIENT_SECRET"] :
      contains(output.required_secrets.env_vars, name) && !contains(keys(render_web_service.product.env_vars), name)
    ])
    error_message = "The Google Calendar OAuth client must come from the env group, set by hand, never from Terraform."
  }
  assert {
    condition     = render_env_group_link.secrets.service_ids == toset([render_web_service.product.id])
    error_message = "Only production gets the credentials."
  }
  assert {
    condition     = !contains(keys(render_web_service.product.env_vars), "STATE_DB_URL")
    error_message = "Production's STATE_DB_URL holds a password: it must come from the env group, never from Terraform."
  }
  assert {
    condition     = contains(output.required_secrets.env_vars, "STATE_DB_URL")
    error_message = "STATE_DB_URL must be listed as a secret set by hand in the env group."
  }
  assert {
    condition     = render_web_service.product.env_vars["PUBLIC_BASE_URL"].value == "https://ospsd-team4-product.onrender.com"
    error_message = "PUBLIC_BASE_URL must default to the service's onrender.com URL."
  }
  assert {
    condition = alltrue([
      for name in ["CLERK_ISSUER", "CLERK_CLIENT_ID", "CLERK_CLIENT_SECRET", "CLERK_SECRET_KEY"] :
      contains(output.required_secrets.env_vars, name) && !contains(keys(render_web_service.product.env_vars), name)
    ])
    error_message = "Production's Clerk values must come from the env group, set by hand, never from Terraform."
  }
  assert {
    condition     = length(render_web_service.disposable) == 0 && output.disposable_service_id == null
    error_message = "The disposable service must be off by default."
  }
}

run "later_digests_are_left_to_releases" {
  variables {
    bootstrap_image_digest = "sha256:2222222222222222222222222222222222222222222222222222222222222222"
  }
  command = plan

  assert {
    condition     = render_web_service.product.runtime_source.image.digest == "sha256:1111111111111111111111111111111111111111111111111111111111111111"
    error_message = "A new digest must not replace the one the service already runs."
  }
}

run "disposable_service_runs_the_fakes_without_secrets" {
  variables {
    disposable_enabled     = true
    bootstrap_image_digest = "sha256:3333333333333333333333333333333333333333333333333333333333333333"
  }

  assert {
    condition     = render_web_service.disposable[0].name == "ospsd-team4-product-disposable"
    error_message = "The disposable service must have its own name and URL."
  }
  assert {
    condition     = render_web_service.disposable[0].runtime_source.image.digest == "sha256:3333333333333333333333333333333333333333333333333333333333333333"
    error_message = "A newly created disposable service must start on the given digest."
  }
  assert {
    condition = alltrue([
      for name in ["TRELLO_CONNECTOR", "GOOGLE_CALENDAR_CONNECTOR", "DROPBOX_CONNECTOR"] :
      startswith(render_web_service.disposable[0].env_vars[name].value, "ospsd_team4_product.fakes.connectors:")
    ])
    error_message = "The disposable service must select the fake connectors."
  }
  assert {
    condition = alltrue([
      for name in ["GOOGLE_CALENDAR_CLIENT_ID", "GOOGLE_CALENDAR_CLIENT_SECRET"] :
      !contains(keys(render_web_service.disposable[0].env_vars), name)
    ])
    error_message = "The disposable service needs no Google client."
  }
  assert {
    condition = alltrue([
      for name in var.refused_variables :
      !contains(keys(render_web_service.disposable[0].env_vars), name)
    ])
    error_message = "The disposable service refuses to start with an old provider variable or shared credential set."
  }
  assert {
    condition     = contains(keys(render_web_service.disposable[0].env_vars), "TOKEN_ENCRYPTION_KEYS")
    error_message = "The disposable service must have a token encryption key, or it refuses to start."
  }
  assert {
    condition = alltrue([
      for name in ["PUBLIC_BASE_URL", "CLERK_ISSUER", "CLERK_CLIENT_ID", "CLERK_CLIENT_SECRET", "CLERK_SECRET_KEY"] :
      contains(keys(render_web_service.disposable[0].env_vars), name)
    ])
    error_message = "The disposable service must have every sign-in variable, or it refuses to start."
  }
  assert {
    condition     = render_web_service.disposable[0].env_vars["PUBLIC_BASE_URL"].value == "https://ospsd-team4-product-disposable.onrender.com"
    error_message = "The disposable service's PUBLIC_BASE_URL must be its own URL."
  }
  assert {
    condition     = render_web_service.disposable[0].env_vars["STATE_DB_URL"].value == "memory://"
    error_message = "The disposable service must use the in-memory state store, never production's database."
  }
  assert {
    condition     = !contains(render_env_group_link.secrets.service_ids, render_web_service.disposable[0].id)
    error_message = "The disposable service must not get the credentials."
  }
  assert {
    condition     = render_web_service.product.runtime_source.image.digest == "sha256:1111111111111111111111111111111111111111111111111111111111111111"
    error_message = "Creating the disposable service must not touch production's digest."
  }
}

run "public_base_url_can_be_overridden" {
  command = plan
  variables {
    public_base_url = "https://focus-day.onrender.com"
  }

  assert {
    condition     = render_web_service.product.env_vars["PUBLIC_BASE_URL"].value == "https://focus-day.onrender.com"
    error_message = "A given public_base_url must replace the default."
  }
}

run "rejects_a_public_base_url_with_a_trailing_slash" {
  command = plan
  variables {
    public_base_url = "https://focus-day.onrender.com/"
  }
  expect_failures = [var.public_base_url]
}

run "rejects_a_tag_as_the_digest" {
  command = plan
  variables {
    bootstrap_image_digest = "latest"
  }
  expect_failures = [var.bootstrap_image_digest]
}

run "rejects_an_image_repo_with_a_tag" {
  command = plan
  variables {
    image_repo = "ghcr.io/tyler-arciniaga/ospsd-team4-product:latest"
  }
  expect_failures = [var.image_repo]
}

run "site_verification_is_unset_by_default" {
  command = plan
  assert {
    condition     = !contains(keys(render_web_service.product.env_vars), "GOOGLE_SITE_VERIFICATION")
    error_message = "GOOGLE_SITE_VERIFICATION must not be set until the team has the Search Console token."
  }
}

run "site_verification_is_passed_when_given" {
  command = plan
  variables {
    google_site_verification = "abc_DEF-123"
  }
  assert {
    condition     = render_web_service.product.env_vars["GOOGLE_SITE_VERIFICATION"].value == "abc_DEF-123"
    error_message = "A given Search Console token must reach the service."
  }
}

run "rejects_a_bad_site_verification" {
  command = plan
  variables {
    google_site_verification = "bad value\"><"
  }
  expect_failures = [var.google_site_verification]
}

run "rejects_a_bad_env_group_id" {
  command = plan
  variables {
    secrets_env_group_id = "not-a-group"
  }
  expect_failures = [var.secrets_env_group_id]
}

run "agent_is_optional" {
  command = plan

  # Explicit, not the default: CI exports TF_VAR_agent_env_group_id once
  # the agent is deployed, and `terraform test` reads it.
  variables {
    agent_env_group_id = ""
  }

  assert {
    condition     = length(render_web_service.agent) == 0
    error_message = "Existing installations should not provision an agent until configured."
  }
}

run "agent_runs_the_released_image_with_its_own_credentials" {
  command = plan

  variables {
    agent_env_group_id = "evg-agent00001"
    public_base_url    = "https://product.example.org"
  }

  assert {
    condition = (
      render_web_service.agent[0].runtime_source.image.digest == var.bootstrap_image_digest &&
      render_web_service.agent[0].runtime_source.image.image_url == var.image_repo &&
      render_web_service.agent[0].env_vars["ASGI_APP"].value == "ospsd_team4_agent.main:app" &&
      render_web_service.agent[0].env_vars["PRODUCT_API_URL"].value == var.public_base_url &&
      render_env_group_link.agent[0].env_group_id == var.agent_env_group_id
    )
    error_message = "The agent must use the release image, production API and agent environment group."
  }
}
