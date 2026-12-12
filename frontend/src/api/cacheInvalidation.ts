/**
 * Automatic cache invalidation for mutating API calls.
 *
 * ## Why this exists
 *
 * `lib/queryClient.ts` sets `refetchOnWindowFocus: false` and a 3-minute
 * `staleTime`, and justifies both with: *"Mutations call invalidateQueries
 * immediately … Mutations + invalidateQueries handle freshness correctly."*
 *
 * That assumption was false in **40 of 45** files that mutate. Only five
 * invalidated anything. With nothing else to correct the cache, a deleted row
 * stayed on screen until a hard reload — the reported symptom was deleting a
 * container and still seeing it in the list. `ContainerDetail` is typical: it
 * held state in `useState`, called `containersApi.delete()` directly, and
 * navigated back to a `ContainerList` reading a cached `useInfiniteQuery`.
 * A `useDeleteContainer` hook that *would* have invalidated existed and was
 * never used.
 *
 * ## The approach
 *
 * Rather than patch 40 call sites — which leaves the 41st free to reintroduce
 * the bug — invalidation happens once, here, keyed off the request path. Any
 * successful non-GET invalidates the query roots its path affects, whether the
 * caller used a hook, a direct `fetch`, or something written next year.
 *
 * `api/cacheInvalidation.test.ts` asserts every mutating path declared in
 * `api/*.ts` matches a rule, so adding an endpoint without a mapping fails CI
 * instead of silently going stale.
 *
 * ## Deliberate choices
 *
 * - **Invalidate roots, not exact keys.** A list's key includes its filters
 *   (`['containers','list',{status:'loading'}]`), and a mutation cannot know
 *   which filter combinations are cached. Invalidating `['containers']` covers
 *   every one. React Query only refetches queries with active observers, so the
 *   cost is bounded by what is actually on screen.
 * - **Cross-domain effects are explicit.** Deleting a container frees its
 *   packing lists; approving a packing list moves container CBM and can create
 *   billing. Those are listed per rule rather than left to the caller.
 * - **Fire-and-forget.** Invalidation never rejects into the caller's `await`,
 *   so a cache hiccup cannot turn a successful write into a UI error.
 */

import {
  announcementKeys,
  billingKeys,
  claimKeys,
  configKeys,
  containerCapacityKeys,
  containerKeys,
  customerKeys,
  customerNotifKeys,
  disputeKeys,
  maintenanceKeys,
  manifestKeys,
  missingItemKeys,
  notifLogKeys,
  onboardingRequestKeys,
  packingListKeys,
  platformAdminKeys,
  platformApprovalKeys,
  platformAuditKeys,
  platformControlKeys,
  platformDashboardKeys,
  platformMeKeys,
  platformOpsKeys,
  platformOverviewKeys,
  platformRevenueKeys,
  platformSettingsKeys,
  platformSupportKeys,
  platformTemplateKeys,
  platformTenantKeys,
  refundKeys,
  releaseNoteKeys,
  seizedItemKeys,
  staffKeys,
  staffNotifKeys,
  tenantApprovalKeys,
  warehouseKeys,
} from './keys'

type KeyRoot = readonly unknown[]

interface Rule {
  /** Matched against the request path (query string already stripped). */
  test: RegExp
  /** Query roots to invalidate. Empty = nothing is cached for this path. */
  roots: KeyRoot[]
}

/**
 * Ordered: the FIRST match wins, so more specific paths must come first.
 * `/v1/claims/seized-items/{id}` has to precede `/v1/claims/...`.
 */
const RULES: Rule[] = [
  // ── Public / unauthenticated: nothing is cached before sign-in ───────────
  { test: /^\/v1\/(register|activate|invites|onboarding-requests)(\/|$)/, roots: [] },
  // Presigned-URL mints create no domain state of their own.
  { test: /^\/v1\/uploads\/presigned-url$/, roots: [] },

  // ── Claims: sub-resources before the generic claims rule ────────────────
  { test: /^\/v1\/claims\/seized-items(\/|$)/, roots: [seizedItemKeys.all, claimKeys.all] },
  { test: /^\/v1\/claims\/missing-items(\/|$)/, roots: [missingItemKeys.all, claimKeys.all] },
  // Resolving a claim can trigger a refund, and a claim is raised against a billing record.
  { test: /^\/v1\/claims(\/|$)/, roots: [claimKeys.all, refundKeys.all, billingKeys.all, tenantApprovalKeys.all] },

  // ── Billing: disputes and carryovers before the generic billing rule ────
  { test: /^\/v1\/billing\/disputes\//, roots: [disputeKeys.all, billingKeys.all] },
  { test: /^\/v1\/billing\/carryovers\//, roots: [billingKeys.all] },
  { test: /^\/v1\/billing(\/|$)/, roots: [billingKeys.all, disputeKeys.all] },

  // ── Containers ──────────────────────────────────────────────────────────
  // A container's packing lists move with it: deleting or cancelling one frees
  // them, and a status change is what the tracking view reads.
  // Moving a container to `cleared` invoices its customers, so billing views (and the
  // unbilled queue under billingKeys) must refresh with it.
  { test: /^\/v1\/containers(\/|$)/, roots: [containerKeys.all, packingListKeys.all, billingKeys.all] },

  // ── Packing lists ───────────────────────────────────────────────────────
  // Approving consumes container capacity/CBM and can generate billing, so both
  // move even though the request path mentions neither.
  {
    test: /^\/v1\/packing-lists(\/|$)/,
    roots: [packingListKeys.all, containerKeys.all, billingKeys.all],
  },

  // ── Manifests ───────────────────────────────────────────────────────────
  // Verification advances the container and can surface discrepancies as claims.
  { test: /^\/v1\/manifests(\/|$)/, roots: [manifestKeys.all, containerKeys.all, claimKeys.all] },

  // ── Payments ────────────────────────────────────────────────────────────
  // Every payment path settles money against a billing record; confirming one
  // can also unlock a release note.
  { test: /^\/v1\/payments(\/|$)/, roots: [billingKeys.all, releaseNoteKeys.all] },

  // ── Release notes ───────────────────────────────────────────────────────
  // Recording a pickup updates the shipment the container list reports on.
  {
    test: /^\/v1\/release-notes(\/|$)/,
    roots: [releaseNoteKeys.all, billingKeys.all, containerKeys.all, tenantApprovalKeys.all],
  },

  // ── Refunds ─────────────────────────────────────────────────────────────
  { test: /^\/v1\/refunds(\/|$)/, roots: [refundKeys.all, billingKeys.all, tenantApprovalKeys.all] },

  // ── Warehouses ──────────────────────────────────────────────────────────
  // The picker on the packing-list form and the release-note letterhead both
  // read this list, so a rename or a new default must reach them.
  {
    test: /^\/v1\/warehouses(\/|$)/,
    roots: [warehouseKeys.all, packingListKeys.all, releaseNoteKeys.all],
  },

  // ── Customers ───────────────────────────────────────────────────────────
  // Anonymising or renaming a customer changes how they read on every list that
  // joins their name.
  {
    test: /^\/v1\/customers(\/|$)/,
    roots: [customerKeys.all, billingKeys.all, packingListKeys.all, claimKeys.all],
  },

  // ── Notifications: specific buckets before the generic rule ─────────────
  { test: /^\/v1\/notifications\/announcements(\/|$)/, roots: [announcementKeys.all, tenantApprovalKeys.all] },
  { test: /^\/v1\/notifications\/announce$/, roots: [announcementKeys.all, tenantApprovalKeys.all] },
  { test: /^\/v1\/notifications\/customer(\/|$)/, roots: [customerNotifKeys.all] },
  { test: /^\/v1\/notifications\/staff(\/|$)/, roots: [staffNotifKeys.all] },
  { test: /^\/v1\/notifications\/log(\/|$)/, roots: [notifLogKeys.all] },

  // ── Tenant config: narrower paths first ─────────────────────────────────
  { test: /^\/v1\/tenant\/container-capacities(\/|$)/, roots: [containerCapacityKeys.all] },
  // A charge type or CBM/dollar rate change re-prices what billing displays.
  { test: /^\/v1\/tenant\/charge-types(\/|$)/, roots: [configKeys.all, billingKeys.all] },
  { test: /^\/v1\/tenant\/(cbm-rate|dollar-rate)$/, roots: [configKeys.all, billingKeys.all] },
  { test: /^\/v1\/tenant\/notification-templates(\/|$)/, roots: [configKeys.all] },
  { test: /^\/v1\/tenant\/policies(\/|$)/, roots: [configKeys.all, tenantApprovalKeys.all] },
  { test: /^\/v1\/tenant\/security(\/|$)/, roots: [configKeys.all, staffKeys.all] },
  { test: /^\/v1\/tenant\/auth\/step-up$/, roots: [configKeys.all] },
  { test: /^\/v1\/tenant\/webhooks\/deliveries(\/|$)/, roots: [configKeys.all] },
  { test: /^\/v1\/tenant\/scheduled-reports(\/|$)/, roots: [configKeys.all] },
  { test: /^\/v1\/tenant\/export(\/|$)/, roots: [configKeys.all] },
  { test: /^\/v1\/tenants\/me\/plan(\/|$)/, roots: [configKeys.all] },
  { test: /^\/v1\/tenant\/config(\/|$)/, roots: [configKeys.all] },
  // Toggling the public signup link is tenant configuration; the card
  // showing it reads through the same config root.
  { test: /^\/v1\/tenant\/registration-link$/, roots: [configKeys.all] },
  { test: /^\/v1\/tenant\/users(\/|$)/, roots: [staffKeys.all] },
  // The signed-in user's own profile feeds the shell, and their name appears as
  // an actor on staff lists.
  { test: /^\/v1\/tenant\/me$/, roots: [staffKeys.all, configKeys.all] },

  // ── Platform ────────────────────────────────────────────────────────────
  { test: /^\/v1\/platform\/onboarding-requests(\/|$)/, roots: [onboardingRequestKeys.all] },
  // Provisioning a tenant closes the lead it came from, and changes the dashboard's totals and its activity feed.
  // An offboarding now opens a two-person approval instead of acting (platform audit Phase 1).
  {
    test: /^\/v1\/platform\/tenants(\/|$)/,
    roots: [
      platformRevenueKeys.all,
      platformControlKeys.all,
      platformSupportKeys.all,
      platformTenantKeys.all,
      onboardingRequestKeys.all,
      platformDashboardKeys.all,
      platformAuditKeys.all,
      platformApprovalKeys.all,
      platformOverviewKeys.all,
    ],
  },
  // Plan limits change every tenant's effective limits (the tenant list shows users x/limit). A new gateway key or
  // turning maintenance on opens an approval.
  {
    test: /^\/v1\/platform\/(settings|plans|plan-versions)(\/|$)/,
    roots: [platformSettingsKeys.all, platformTenantKeys.all, platformAuditKeys.all, platformApprovalKeys.all, platformRevenueKeys.all],
  },
  // A default template changes what every tenant without its own wording sends, and what their editors show (Phase 5c).
  { test: /^\/v1\/platform\/notification-templates(\/|$)/, roots: [platformTemplateKeys.all, platformAuditKeys.all, configKeys.all] },
  // A flag change alters what every tenant on a plan, or one tenant, sees (Phase 4c).
  { test: /^\/v1\/platform\/feature-flags(\/|$)/, roots: [platformControlKeys.all, platformAuditKeys.all] },
  // A decided approval runs its action: any of the tenant, settings, operations and audit views may now be out of date.
  {
    test: /^\/v1\/platform\/approvals(\/|$)/,
    roots: [
      platformApprovalKeys.all,
      platformTenantKeys.all,
      platformSettingsKeys.all,
      platformDashboardKeys.all,
      platformAuditKeys.all,
      platformOpsKeys.all,
      platformRevenueKeys.all,
    ],
  },
  // Asking for a job run opens an approval, or (sole admin) queues the run (platform audit Phase 3a).
  { test: /^\/v1\/platform\/ops(\/|$)/, roots: [platformOpsKeys.all, platformApprovalKeys.all, platformAuditKeys.all] },
  // Scheduling a window opens an approval; cancelling or ending one, or an announcement, changes what tenants see.
  {
    test: /^\/v1\/platform\/(maintenance-windows|announcements)(\/|$)/,
    roots: [platformOpsKeys.all, platformApprovalKeys.all, platformAuditKeys.all, maintenanceKeys.all],
  },
  // A tenant admin read a notice from ShipX.
  { test: /^\/v1\/tenant\/platform-notices(\/|$)/, roots: [maintenanceKeys.all] },
  { test: /^\/v1\/platform\/admins(\/|$)/, roots: [platformAdminKeys.all, platformMeKeys.all, platformAuditKeys.all] },
  // Re-authenticating writes an audit row and changes nothing on screen.
  { test: /^\/v1\/platform\/auth\/step-up$/, roots: [platformAuditKeys.all] },
  // Finance Phase 5: period close/reopen and Credit/Debit Notes refresh period, tax, notes, and billing views.
  { test: /^\/v1\/finance\/(periods|notes)(\/|$)/, roots: [['finance'], billingKeys.all] },
  // Ending an impersonation session appends to the platform audit log and changes the session lists (Phase 3c).
  { test: /^\/v1\/platform\/impersonation(\/|$)/, roots: [platformAuditKeys.all, platformSupportKeys.all, platformTenantKeys.all] },
]

/** The rule for a path, or undefined when nothing matches. */
export function ruleForPath(path: string): Rule | undefined {
  const clean = path.split('?')[0] ?? path
  return RULES.find((r) => r.test.test(clean))
}

/** Exposed for the drift test; not part of the runtime contract. */
export const INVALIDATION_RULES: readonly Rule[] = RULES
