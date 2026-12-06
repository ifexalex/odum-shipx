variable "name_prefix" {
  description = "Resource name prefix (project-environment)."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group to create resources in."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "common_tags" {
  description = "Tags applied to all resources."
  type        = map(string)
}

variable "content_security_policy" {
  description = "CSP header value for the SPA."
  type        = string
}

variable "enable_api_origin" {
  description = "Whether to provision the Front Door /v1/* and /health API origin + route. Kept as a plan-time boolean (separate from api_origin_host) so cold-start applies from empty state succeed in one pass."
  type        = bool
  default     = true
}

variable "api_origin_host" {
  description = "API Container App ingress FQDN. When enable_api_origin is true, Front Door serves /v1/* and /health from it so the API is same-origin with the SPA (first-party auth cookies, no CORS)."
  type        = string
  default     = ""
}

variable "enable_claims_origin" {
  description = "Whether Front Door serves /token-claims from the Entra claims Container App. Plan-time boolean, like enable_api_origin."
  type        = bool
  default     = true
}

variable "claims_origin_host" {
  description = "Entra claims Container App ingress FQDN. Behind Front Door its address is the stable Front Door hostname, so Entra's custom authentication extension (target URL and api://<host>/<app id> resource id) never changes when the Container Apps environment is rebuilt with a new random domain."
  type        = string
  default     = ""
}

variable "frontdoor_profile_id" {
  description = "Resource id of the Front Door profile (created at the root; see the note in main.tf)."
  type        = string
}

variable "frontdoor_profile_name" {
  description = "Name of that Front Door profile, re-exported for the CI cache purge."
  type        = string
}
