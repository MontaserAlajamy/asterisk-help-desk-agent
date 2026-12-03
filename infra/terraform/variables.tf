variable "region" {
  description = "AWS region. eu-north-1 (Stockholm) is enabled on the account; me-central-1 (UAE) is opt-in."
  type        = string
  default     = "eu-north-1"
}

variable "project" {
  type    = string
  default = "ai-support-line"
}

variable "instance_type" {
  description = "Asterisk + voice gateway + agent + Postgres in cloud-voice mode need about 500 MB; 2 GB leaves headroom."
  type        = string
  default     = "t3.small"
}

variable "root_volume_gb" {
  type    = number
  default = 20
}

variable "sip_allowed_cidrs" {
  description = "Who may reach SIP (5060/udp): your IP and the SIP provider's. Empty = no public SIP (browser phone only)."
  type        = list(string)
  default     = []
}

variable "budget_email" {
  description = "Where the budget alert goes. Set it with TF_VAR_budget_email; it is not stored in the repo."
  type        = string
}

variable "budget_limit_usd" {
  type    = number
  default = 10
}

variable "recordings_days" {
  description = "Recordings and transcripts are deleted after this many days."
  type        = number
  default     = 30
}

variable "auto_stop_idle_minutes" {
  description = "Stop the server when no call is active (AiSupportLine/ActiveCalls) for this long. Multiple of 5."
  type        = number
  default     = 120
  validation {
    condition     = var.auto_stop_idle_minutes % 5 == 0 && var.auto_stop_idle_minutes >= 10 && var.auto_stop_idle_minutes <= 1440
    error_message = "auto_stop_idle_minutes must be a multiple of 5 between 10 and 1440 (the alarm period is 300 s)."
  }
}

variable "secrets_version" {
  description = "Bump to regenerate the SIP, database and start-link secrets in SSM (write-only, never in the state)."
  type        = number
  default     = 1
}

variable "power_reserved_concurrency" {
  description = "Reserved concurrency of the start-link Lambda. -1 = unreserved (new accounts have a low concurrency limit and AWS refuses a reservation); set 2 when the account limit allows it."
  type        = number
  default     = -1
}
