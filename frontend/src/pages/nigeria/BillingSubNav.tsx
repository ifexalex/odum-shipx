import type { JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import { isFinanceOrAdminRole } from '../../auth/permissions'
import { useSession } from '../../auth/useSession'
import { Tabs } from '../../shell/Tabs'

export type BillingSubNavTab = 'invoices' | 'disputes' | 'carryovers'

const TABS: { key: BillingSubNavTab; label: string; to: string; financeOnly?: boolean }[] = [
  { key: 'invoices', label: 'Invoices', to: '/billing' },
  { key: 'disputes', label: 'CBM disputes', to: '/billing/disputes' },
  { key: 'carryovers', label: 'Carryovers', to: '/billing/carryovers', financeOnly: true },
]

/**
 * Shared sub-navigation across the Billing workspace (Invoices · CBM disputes · Carryovers).
 * Hidden for China office staff (disputes only); Carryovers tab is shown to Finance & Admin only.
 */
export function BillingSubNav({ active }: { active: BillingSubNavTab }): JSX.Element | null {
  const navigate = useNavigate()
  const { session } = useSession()
  const role = session?.role
  const isFinanceOrAdmin = isFinanceOrAdminRole(role)

  if (!isFinanceOrAdmin && role !== 'nigeria_office_staff') {
    return null
  }

  const visibleTabs = isFinanceOrAdmin ? TABS : TABS.filter((t) => !t.financeOnly)

  return (
    <Tabs
      items={visibleTabs.map(({ key, label }) => ({ key, label }))}
      active={active}
      onChange={(key) => {
        const target = visibleTabs.find((t) => t.key === key)
        if (target && target.key !== active) navigate(target.to)
      }}
    />
  )
}
