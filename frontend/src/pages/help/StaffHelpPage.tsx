/**
 * Role-Scoped Staff Help Center (/help).
 *
 * `tenant_admin` sees all 5 tenant staff handbooks (for team training and audit);
 * non-admin staff see only the handbook(s) matching their assigned role(s).
 */
import { useMemo, type JSX } from 'react'
import { useSession } from '../../auth/useSession'
import { PageHeader } from '../../shell/PageHeader'
import { guidesForStaffRoles } from './guideCatalog'
import { HelpViewer } from './staffHelpPage/HelpViewer'

export function StaffHelpPage(): JSX.Element {
  const { session } = useSession()
  const roles = session?.roles ?? []
  const guides = useMemo(() => guidesForStaffRoles(roles), [roles])
  const isAdmin = roles.includes('tenant_admin')

  return (
    <>
      <PageHeader
        title="Help & user guide"
        meta={
          isAdmin
            ? 'All team handbooks for your company — use Print / Save PDF to share SOPs with new hires.'
            : 'Role-specific operational guide tailored to your assigned permissions.'
        }
      />
      <HelpViewer guides={guides} />
    </>
  )
}
