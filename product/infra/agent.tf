variable "agent_env_group_id" {
  description = "Render environment group containing only GEMINI_API_KEY. An empty value disables the agent."
  type        = string
  default     = ""

  validation {
    condition     = var.agent_env_group_id == "" || can(regex("^evg-[a-z0-9]+$", var.agent_env_group_id))
    error_message = "Use a Render environment group ID or leave it empty."
  }
}

resource "render_web_service" "agent" {
  count = var.agent_env_group_id == "" ? 0 : 1

  name              = "${var.service_name}-agent"
  plan              = "free"
  region            = var.region
  health_check_path = "/healthz"

  runtime_source = {
    image = {
      image_url = var.image_repo
      digest    = var.bootstrap_image_digest
    }
  }

  env_vars = {
    ASGI_APP         = { value = "ospsd_team4_agent.main:app" }
    PRODUCT_API_URL  = { value = local.production_url }
    GEMINI_MODEL     = { value = "gemini-3.5-flash-lite" }
    DEFAULT_TIMEZONE = { value = var.default_timezone }
  }

  lifecycle {
    ignore_changes = [runtime_source.image.digest]
    precondition {
      condition     = var.agent_env_group_id != var.secrets_env_group_id
      error_message = "Create a separate environment group for the agent's Gemini key."
    }
  }
}

resource "render_env_group_link" "agent" {
  count        = length(render_web_service.agent)
  env_group_id = var.agent_env_group_id
  service_ids  = [render_web_service.agent[count.index].id]
}

output "agent_service_id" {
  value = one(render_web_service.agent[*].id)
}

output "agent_service_url" {
  value = one(render_web_service.agent[*].url)
}
