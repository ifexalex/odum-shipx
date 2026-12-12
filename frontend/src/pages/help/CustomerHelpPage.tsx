/**
 * White-Labeled End-Customer Help Center (/my-help).
 *
 * Interpolates the live tenant's display name (`branding.display_name`) into
 * the customer portal guide so importers see a cohesive branded handbook with
 * zero ShipX B2B pricing or staff-control leakage.
 */
import { useMemo, type JSX } from 'react'
import { useSession } from '../../auth/useSession'
import { useBranding } from '../../hooks/useConfig'
import { PageHeader } from '../../shell/PageHeader'
import { CUSTOMER_GUIDE, interpolateGuide } from './guideCatalog'
import { HelpViewer } from './staffHelpPage/HelpViewer'

export function CustomerHelpPage(): JSX.Element {
  const { session } = useSession()
  const { branding } = useBranding(!!session)
  const companyName = branding?.display_name?.trim()

  const whiteLabeledGuide = useMemo(
    () => ({
      ...CUSTOMER_GUIDE,
      markdown: interpolateGuide(CUSTOMER_GUIDE.markdown, companyName),
    }),
    [companyName],
  )

  return (
    <>
      <PageHeader
        title="Help & customer guide"
        meta={
          companyName
            ? `How to track shipments, pay invoices, and collect cargo with ${companyName}.`
            : 'How to track shipments, pay invoices, collect cargo, and submit disputes or refund requests.'
        }
      />
      <HelpViewer guides={[whiteLabeledGuide]} />
    </>
  )
}
