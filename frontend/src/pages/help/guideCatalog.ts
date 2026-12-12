/**
 * Single-source-of-truth client documentation catalog.
 *
 * Imports the Markdown files directly from `docs/user-guides/` at build time
 * via Vite's `@user-guides` alias and enforces strict audience & role scoping:
 * - Public (`/guide`): product overview only.
 * - Staff (`/help`): `tenant_admin` sees all 5 staff handbooks; non-admin staff
 *   see only the handbook(s) for their assigned role(s).
 * - Customer (`/my-help`): white-labeled end-customer guide with live tenant name.
 */
import productOverviewMd from '@user-guides/public/product-overview.md?raw'
import tenantAdminMd from '@user-guides/staff/tenant-admin.md?raw'
import chinaOfficeMd from '@user-guides/staff/china-office.md?raw'
import nigeriaOfficeMd from '@user-guides/staff/nigeria-office.md?raw'
import warehouseMd from '@user-guides/staff/warehouse.md?raw'
import financeTeamMd from '@user-guides/staff/finance-team.md?raw'
import customerGuideMd from '@user-guides/customer/customer-guide.md?raw'
import type { UserRole } from '../../auth/types'

export type GuideId =
  | 'product-overview'
  | 'tenant-admin'
  | 'china-office'
  | 'nigeria-office'
  | 'warehouse'
  | 'finance-team'
  | 'customer-guide'

export interface UserGuideDoc {
  id: GuideId
  title: string
  audienceLabel: string
  summary: string
  markdown: string
}

export interface GuideSectionHeading {
  id: string
  level: 2 | 3
  text: string
}

export const PUBLIC_GUIDE: UserGuideDoc = {
  id: 'product-overview',
  title: 'ShipX product & onboarding guide',
  audienceLabel: 'Public overview',
  summary: 'End-to-end China → Nigeria workflow, role responsibilities, security highlights, and onboarding checklist.',
  markdown: productOverviewMd,
}

export const CUSTOMER_GUIDE: UserGuideDoc = {
  id: 'customer-guide',
  title: 'Customer portal guide',
  audienceLabel: 'Customer help',
  summary: 'Track shipments by container, pay invoices, collect cargo, and manage disputes or refunds.',
  markdown: customerGuideMd,
}

const TENANT_ADMIN_GUIDE: UserGuideDoc = {
  id: 'tenant-admin',
  title: 'Tenant Admin',
  audienceLabel: 'Admin handbook',
  summary: 'Company setup, FX & CBM tariffs, Paystack/payout bank setup, policies, staff roles, approvals, and plan billing.',
  markdown: tenantAdminMd,
}

const FINANCE_TEAM_GUIDE: UserGuideDoc = {
  id: 'finance-team',
  title: 'Finance team',
  audienceLabel: 'Accounting & Finance Manager',
  summary: 'Finance Workbench, reconciliation, reversals, refunds & payout batches, container P&L, period close, VAT/WHT, and ERP export.',
  markdown: financeTeamMd,
}

const NIGERIA_OFFICE_GUIDE: UserGuideDoc = {
  id: 'nigeria-office',
  title: 'Nigeria office',
  audienceLabel: 'Destination operations',
  summary: 'Container arrival, manifest verification & offload PDFs, release notes, storage allowances, claims, and announcements.',
  markdown: nigeriaOfficeMd,
}

const CHINA_OFFICE_GUIDE: UserGuideDoc = {
  id: 'china-office',
  title: 'China office',
  audienceLabel: 'Origin operations',
  summary: 'Work queue, containers, packing lists, Excel/manifest imports, bilingual PDFs, and CBM/missing-item checks.',
  markdown: chinaOfficeMd,
}

const WAREHOUSE_GUIDE: UserGuideDoc = {
  id: 'warehouse',
  title: 'Warehouse',
  audienceLabel: 'Pickup & handover',
  summary: 'Pickup queue, QR/6-digit code verification, recipient & delegate ID capture, and cargo handover.',
  markdown: warehouseMd,
}

export const ALL_STAFF_GUIDES: readonly UserGuideDoc[] = [
  TENANT_ADMIN_GUIDE,
  FINANCE_TEAM_GUIDE,
  NIGERIA_OFFICE_GUIDE,
  CHINA_OFFICE_GUIDE,
  WAREHOUSE_GUIDE,
]

/**
 * Return the staff handbook(s) a signed-in user is permitted to read.
 *
 * `tenant_admin` gets all 5 handbooks so they can train and audit every
 * department. Non-admin staff see only the handbook(s) for their assigned
 * role(s), preserving the clean Finance vs. Nigeria ops separation.
 */
export function guidesForStaffRoles(roles: readonly UserRole[]): UserGuideDoc[] {
  if (roles.includes('tenant_admin')) {
    return [...ALL_STAFF_GUIDES]
  }
  const visible: UserGuideDoc[] = []
  const add = (doc: UserGuideDoc): void => {
    if (!visible.some((d) => d.id === doc.id)) visible.push(doc)
  }
  if (roles.includes('finance_manager') || roles.includes('accounting_staff')) add(FINANCE_TEAM_GUIDE)
  if (roles.includes('nigeria_office_staff')) add(NIGERIA_OFFICE_GUIDE)
  if (roles.includes('china_office_staff')) add(CHINA_OFFICE_GUIDE)
  if (roles.includes('warehouse_attendant')) add(WAREHOUSE_GUIDE)
  return visible
}

/**
 * Interpolate white-label placeholders in customer documentation.
 * Never falls back to "ShipX" so white-labeled tenants stay unbranded.
 */
export function interpolateGuide(markdown: string, companyName?: string | null): string {
  const brand = companyName?.trim() || 'your logistics provider'
  return markdown.replace(/\{\{company_name\}\}/g, brand)
}

export function slugifyHeading(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9\s-]/g, '')
    .trim()
    .replace(/\s+/g, '-')
}

export function extractHeadings(markdown: string): GuideSectionHeading[] {
  const headings: GuideSectionHeading[] = []
  for (const line of markdown.split(/\r?\n/)) {
    const h2 = /^##\s+(.+)$/.exec(line)
    if (h2?.[1]) {
      const text = h2[1].trim()
      headings.push({ id: slugifyHeading(text), level: 2, text })
      continue
    }
    const h3 = /^###\s+(.+)$/.exec(line)
    if (h3?.[1]) {
      const text = h3[1].trim()
      headings.push({ id: slugifyHeading(text), level: 3, text })
    }
  }
  return headings
}

export interface GuideSearchMatch {
  guideId: GuideId
  guideTitle: string
  sectionId: string
  sectionTitle: string
  snippet: string
}

/** Filter sections across visible guides by a plain-text search query. */
export function searchGuides(guides: readonly UserGuideDoc[], rawQuery: string): GuideSearchMatch[] {
  const q = rawQuery.trim().toLowerCase()
  if (q.length < 2) return []
  const matches: GuideSearchMatch[] = []

  for (const guide of guides) {
    const lines = guide.markdown.split(/\r?\n/)
    let currentTitle = guide.title
    let currentId = ''
    let buffer: string[] = []

    const flush = (): void => {
      const body = buffer.join(' ').replace(/[*`#|]/g, ' ').replace(/\s+/g, ' ').trim()
      if (!body && !currentTitle) return
      const haystack = `${currentTitle} ${body}`.toLowerCase()
      const idx = haystack.indexOf(q)
      if (idx !== -1) {
        const start = Math.max(0, body.toLowerCase().indexOf(q) - 45)
        const snippet = body.slice(Math.max(0, start), Math.max(0, start) + 140).trim()
        matches.push({
          guideId: guide.id,
          guideTitle: guide.title,
          sectionId: currentId,
          sectionTitle: currentTitle,
          snippet: snippet || guide.summary,
        })
      }
    }

    for (const line of lines) {
      const heading = /^#{2,3}\s+(.+)$/.exec(line)
      if (heading?.[1]) {
        flush()
        currentTitle = heading[1].trim()
        currentId = slugifyHeading(currentTitle)
        buffer = []
      } else {
        buffer.push(line)
      }
    }
    flush()
  }

  return matches.slice(0, 12)
}
