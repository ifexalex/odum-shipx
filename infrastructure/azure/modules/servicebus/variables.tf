variable "name_prefix" {
  description = "Resource name prefix (e.g. shipx-prod)."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group."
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

variable "sku" {
  description = "Service Bus namespace SKU. Basic ($0 base + $0.05/M ops) supports queues with max_delivery_count, lock_duration <= PT5M, dead-lettering on expiration, and default_message_ttl <= P14D. Use Standard only if Topics/Subscriptions or duplicate detection are needed."
  type        = string
  default     = "Basic"
}
