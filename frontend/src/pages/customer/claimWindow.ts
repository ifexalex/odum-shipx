/**
 * The damage claim window in the portal's words (journey audit CU-13).
 *
 * The window is a tenant setting (`claims.window_days`, `GET /v1/claims/policy`) that runs from the customer's last
 * collection of goods from the container; `services/claims/service.py::file_claim` refuses a claim after it. While
 * the setting loads (or if it can't be read) the copy states the rule without a number rather than guess one.
 */
import { plural } from '../../lib/format'

/** "Report damage within 7 days of collecting your goods". */
export function claimWindowCopy(windowDays: number | undefined): string {
  if (!windowDays) return 'Report damage soon after you collect your goods'
  return `Report damage within ${plural(windowDays, 'day')} of collecting your goods`
}
