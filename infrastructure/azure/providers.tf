provider "azurerm" {
  features {
    resource_group {
      # Azure automatically creates out-of-band resources (such as
      # "Application Insights Smart Detection") inside the RG; allow ephemeral
      # dev teardown (`terraform destroy`) to remove the RG cleanly.
      prevent_deletion_if_contains_resources = false
    }
  }

  # subscription_id is read from ARM_SUBSCRIPTION_ID (or `az login` context).
  # Set via env: ARM_SUBSCRIPTION_ID / ARM_TENANT_ID / ARM_CLIENT_ID / ARM_CLIENT_SECRET
  # (service principal) or `az login` for local use.
}
