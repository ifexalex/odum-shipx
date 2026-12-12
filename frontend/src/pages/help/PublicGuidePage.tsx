/**
 * Public Product & Onboarding Guide (/guide, unauthenticated).
 *
 * Accessible to prospective freight forwarders and evaluators directly from the
 * marketing landing page without requiring sign-in. Never exposes internal
 * platform-admin mechanics or tenant-specific controls.
 */
import type { JSX } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Button, KolaMark, ShipxWordmark, ThemeToggle } from '../../design/components'
import { PageHeader } from '../../shell/PageHeader'
import { PUBLIC_GUIDE } from './guideCatalog'
import styles from './help.module.css'
import { HelpViewer } from './staffHelpPage/HelpViewer'

export function PublicGuidePage(): JSX.Element {
  const navigate = useNavigate()

  return (
    <div className={styles.publicShell}>
      <header className={[styles.publicTop, styles.noPrint].join(' ')}>
        <div className={styles.publicTopInner}>
          <Link to="/" className={styles.brandLink} aria-label="Back to ShipX home">
            <KolaMark size={26} />
            <ShipxWordmark size={18} />
          </Link>
          <div className={styles.publicActions}>
            <ThemeToggle />
            <Button variant="ghost" size="sm" onClick={() => navigate('/track')}>
              Track shipment
            </Button>
            <Button variant="secondary" size="sm" onClick={() => navigate('/login')}>
              Sign in
            </Button>
            <Button variant="primary" size="sm" onClick={() => navigate('/get-started')}>
              Book a demo
            </Button>
          </div>
        </div>
      </header>

      <main className={styles.publicMain}>
        <PageHeader
          title="ShipX user guide"
          meta="Overview of the China → Nigeria logistics workflow, team roles, security controls, and onboarding checklist."
        />
        <HelpViewer guides={[PUBLIC_GUIDE]} />
      </main>
    </div>
  )
}
