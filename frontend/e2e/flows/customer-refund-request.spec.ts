/**
 * E2E — the customer answers a refund opened for them (journey audit Phase 1c, owner decision JD-3).
 *
 * A refund opens on its own (an overpayment, a CBM correction, a claim's compensation) and waits for the customer to
 * choose credit or a bank transfer, once. The old free-amount request form this spec used to drive always failed
 * (CU-05) and is gone. Seed: `scripts/seed.py` gives the e2e customer (Ngozi) a waiting ₦5,000 refund on INV-A-001.
 * Answering is one-time, so on a re-run without `make stack` this spec skips.
 */
import { expect, test } from '@playwright/test'
import { hasRows, settleNetwork, switchRole } from '../support/roleSwitch'

test.describe('customer refund choice', () => {
  test('a customer gives their bank details for a refund waiting for them, once', async ({ page }) => {
    await switchRole(page, 'customer')
    await page.getByRole('button', { name: /^billing$/i }).click()
    await settleNetwork(page)

    const answer = page.getByRole('link', { name: 'Choose how to get it back' })
    test.skip(!(await hasRows(answer)), 'No refund waiting for the seeded customer (already answered: re-seed with make stack)')
    await answer.click()
    await expect(page).toHaveURL(/\/my-refunds\//)

    await page.getByLabel(/transfer to my bank account/i).check()
    await page.getByRole('textbox', { name: /^bank/i }).fill('Zenith Bank')
    await page.getByLabel(/account number/i).fill('0123456789')
    await page.getByLabel(/account name/i).fill('Ngozi Adeyemi')
    await page.getByRole('button', { name: 'Send my answer' }).click()

    // The answer is stored once; the page then shows it, masked, and no form.
    await expect(page.getByText('Transfer to Zenith Bank ******6789')).toBeVisible({ timeout: 10_000 })
    await expect(page.getByRole('button', { name: 'Send my answer' })).toHaveCount(0)
  })
})
