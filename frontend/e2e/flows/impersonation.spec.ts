/**
 * E2E — a real support (impersonation) session, start to end (impersonation audit IM-07 and IM-13, Phase 2).
 *
 * Until 2026-12-07 this spec faked the session and never called the start endpoint, so nothing noticed that a
 * deployed stack could not sign a token. Now, against the local stack (Flask + Postgres), as the dev shim's default
 * platform admin:
 *
 *   Tenant 360 → Impersonate → reason → step-up (STEP_UP_LOCAL_PASSWORD) → the banner names the tenant and the
 *   starter → the tenant's dashboard loads with the admin's own identity plus X-Support-Session, which the backend checks
 *   against a live session this admin owns (Phase 3) → Exit lands back on that tenant's Tenant 360 → the Support tab
 *   shows the session ended and the pages it opened.
 *
 * It fails if the session cannot be started or checked, if step-up is not asked for, or if exit goes anywhere else.
 * Read-only enforcement is covered by tests/db/test_support.py and the unit suites.
 */
import { expect, test } from '@playwright/test'
import { suppressRoleSwitcherOverlay } from '../support/roleSwitch'

const ACME_TENANT_ID = '10000000-0000-0000-0000-000000000001'
const STEP_UP_PASSWORD = process.env.STEP_UP_LOCAL_PASSWORD || 'local-step-up'

test('a platform admin starts, uses and ends a real support session', async ({ page }) => {
  // A full navigation resets the dev identity to its default, the platform admin.
  await page.goto(`/platform/tenants/${ACME_TENANT_ID}`)
  await suppressRoleSwitcherOverlay(page)

  await page.getByRole('button', { name: 'Impersonate' }).click()
  const start = page.getByRole('dialog', { name: /look inside/i })
  await start.getByLabel('Reason').fill('E2E: support session round trip')
  await start.getByRole('button', { name: 'Start support session' }).click()

  // Starting needs a fresh re-authentication (IM-04).
  const stepUp = page.getByRole('dialog', { name: "Confirm it's you" })
  await stepUp.getByLabel('Password').fill(STEP_UP_PASSWORD)
  const started = page.waitForResponse(
    (r) =>
      r.url().includes(`/v1/platform/tenants/${ACME_TENANT_ID}/impersonate`) &&
      r.request().method() === 'POST' &&
      r.status() === 201,
  )
  // The first tenant read made in the session, answered 200: the admin's own token plus X-Support-Session, which the
  // backend checked against a live session this admin owns (impersonation audit Phase 3, IMD-4 (b)).
  const supportRead = page.waitForResponse(
    (r) =>
      r.url().includes('/v1/') &&
      !r.url().includes('/v1/platform/') &&
      Boolean(r.request().headers()['x-support-session']) &&
      r.status() === 200,
  )
  await stepUp.getByRole('button', { name: 'Confirm' }).click()
  await started
  await supportRead

  // The banner names the tenant and who started it, not an id (IM-13).
  const banner = page.getByRole('alert').filter({ hasText: 'Impersonating' })
  await expect(banner).toContainText('Acme Shipping Ltd')
  await expect(banner).toContainText('Started by')
  await expect(page).toHaveURL(/\/dashboard$/)

  // Exit ends the session and lands on this tenant's Tenant 360 (IM-13).
  const ended = page.waitForResponse(
    (r) => r.url().includes('/v1/platform/impersonation/') && r.request().method() === 'DELETE' && r.status() === 200,
  )
  await banner.getByRole('button', { name: 'Exit impersonation' }).click()
  await ended
  await expect(page).toHaveURL(new RegExp(`/platform/tenants/${ACME_TENANT_ID}$`))
  await expect(page.getByRole('alert').filter({ hasText: 'Impersonating' })).toHaveCount(0)

  // Tenant 360 lists the pages the session opened (IM-09).
  await page.getByRole('tab', { name: 'Support' }).click()
  await page.getByRole('button', { name: /pages opened in/i }).first().click()
  const pages = page.getByRole('dialog', { name: 'Pages opened in this session' })
  await expect(pages.getByText(/^GET \/v1\//).first()).toBeVisible()
})
