# Settings that rarely change. What the services run from is in release.tf.

variable "service_name" {
  description = "Render service name. It also forms the default onrender.com URL."
  type        = string
  default     = "ospsd-team4-product"
}

variable "public_base_url" {
  description = <<-EOT
    The production service's public URL, without a trailing slash. Unset, it
    is https://<service_name>.onrender.com. Set it only if Render gave the
    service a different URL. Clerk's OAuth application must list
    <this URL>/auth/callback as its redirect URI.
  EOT
  type        = string
  default     = null

  validation {
    condition     = var.public_base_url == null || can(regex("^https://[a-z0-9.-]+$", var.public_base_url))
    error_message = "public_base_url must be https://<host> with no path or trailing slash."
  }
}

variable "region" {
  description = "Render region. Virginia (US East) is closest to the team in NYC."
  type        = string
  default     = "virginia"
}

variable "google_site_verification" {
  description = <<-EOT
    The token of the Google Search Console HTML meta tag (the content of
    <meta name="google-site-verification">), which the home page publishes.
    Not a secret. Empty (the default) sets no GOOGLE_SITE_VERIFICATION and
    the page has no tag. Only letters, digits, hyphens and underscores.
  EOT
  type        = string
  default     = ""

  validation {
    condition     = can(regex("^[A-Za-z0-9_-]{0,128}$", var.google_site_verification))
    error_message = "google_site_verification must be 1 to 128 letters, digits, hyphens or underscores, or empty."
  }
}

variable "default_timezone" {
  description = "IANA time zone used when a request gives none."
  type        = string
  default     = "America/New_York"
}
