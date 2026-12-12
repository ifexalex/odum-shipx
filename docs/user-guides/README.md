# ShipX Client-Facing Documentation Suite

This directory is the **single source of truth** for all external/client-facing ShipX documentation. The frontend bundles these Markdown files directly into the in-app Help Center (`frontend/src/pages/help/`) so documentation stays versioned with the application and automatically enforces audience and role boundaries.

## Audience & Visibility Matrix

| Tier | File(s) | Route | Who Can View | Notes |
|---|---|---|---|---|
| **Public (Prospects & Evaluators)** | `public/product-overview.md` | `/guide` | Anyone (no login) | High-level workflow, roles, security overview, onboarding. Never includes internal admin mechanics or SoD bypass details. |
| **Tenant Staff** | `staff/tenant-admin.md`<br>`staff/china-office.md`<br>`staff/nigeria-office.md`<br>`staff/warehouse.md`<br>`staff/finance-team.md` | `/help` | Signed-in tenant staff (role-scoped) | `tenant_admin` can read all 5 staff handbooks (for team training and oversight). Non-admin staff see only the handbook(s) matching their assigned role(s). |
| **End Customers (Importers)** | `customer/customer-guide.md` | `/my-help` | Signed-in `customer` accounts | White-labeled at render time using the tenant's display name (`{{company_name}}`). Never mentions ShipX B2B pricing, internal margins, or staff controls. |
| **Internal Only (NOT here)** | `docs/project docs/`, `docs/runbook.md` | N/A | Engineering & `platform_admin` only | Never bundled into the client app. |

## Maintenance Rule

Whenever a UI workflow, role permission, or customer-facing policy changes, update the matching guide in `docs/user-guides/` in the same PR.
