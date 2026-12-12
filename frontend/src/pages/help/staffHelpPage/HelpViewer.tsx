/**
 * Shared viewer for Public, Staff, and Customer Help Centers.
 *
 * Provides optional multi-guide tabs (for Tenant Admin and multi-role staff),
 * instant section search, sticky "On this page" table of contents, and
 * 1-click Print / Save as PDF.
 */
import { useMemo, useState, type JSX } from 'react'
import { Action, Button, Card, EmptyState, Field } from '../../../design/components'
import { Tabs } from '../../../shell/Tabs'
import {
  extractHeadings,
  searchGuides,
  type GuideId,
  type UserGuideDoc,
} from '../guideCatalog'
import styles from '../help.module.css'
import { MarkdownDoc } from './MarkdownDoc'

export interface HelpViewerProps {
  guides: readonly UserGuideDoc[]
  initialGuideId?: GuideId
}

export function HelpViewer({ guides, initialGuideId }: HelpViewerProps): JSX.Element {
  const firstId = initialGuideId ?? guides[0]?.id ?? 'product-overview'
  const [selectedId, setSelectedId] = useState<GuideId>(firstId)
  const [query, setQuery] = useState('')

  const activeGuide = useMemo(
    () => guides.find((g) => g.id === selectedId) ?? guides[0],
    [guides, selectedId],
  )

  const headings = useMemo(
    () => (activeGuide ? extractHeadings(activeGuide.markdown) : []),
    [activeGuide],
  )

  const matches = useMemo(() => searchGuides(guides, query), [guides, query])

  if (!activeGuide) {
    return <EmptyState title="No user guides available" body="No documentation is assigned to your current role." />
  }

  function jumpTo(guideId: GuideId, sectionId: string): void {
    setSelectedId(guideId)
    setQuery('')
    if (sectionId) {
      window.setTimeout(() => {
        document.getElementById(sectionId)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      }, 40)
    }
  }

  return (
    <div className={styles.page}>
      {guides.length > 1 && (
        <div className={styles.noPrint}>
          <Tabs
            active={activeGuide.id}
            onChange={(key) => setSelectedId(key as GuideId)}
            items={guides.map((g) => ({ key: g.id, label: g.title }))}
          />
        </div>
      )}

      <div className={[styles.toolbar, styles.noPrint].join(' ')}>
        <div className={styles.searchWrap}>
          <Field
            label="Search user guide"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search topics (e.g. Paystack, DVA, offload PDF, period close, pickup)…"
          />
        </div>
        <Button variant="secondary" icon="file" onClick={() => window.print()}>
          Print / Save PDF
        </Button>
      </div>

      {query.trim().length >= 2 && (
        <div className={styles.noPrint}>
          <Card>
            <div className={styles.resultsCard}>
              {matches.length === 0 ? (
                <EmptyState compact title={`No guide sections matching "${query.trim()}"`} />
              ) : (
                matches.map((m, idx) => (
                  <div key={`${m.guideId}-${m.sectionId}-${idx}`} className={styles.resultItem}>
                    <Action onClick={() => jumpTo(m.guideId, m.sectionId)}>
                      {guides.length > 1 ? `${m.guideTitle} · ` : ''}
                      {m.sectionTitle}
                    </Action>
                    <span className={styles.resultMeta}>{m.snippet}</span>
                  </div>
                ))
              )}
            </div>
          </Card>
        </div>
      )}

      <div className={styles.layout}>
        {headings.length > 0 && (
          <aside className={[styles.tocCard, styles.noPrint].join(' ')} aria-label="On this page">
            <Card>
              <p className={styles.tocTitle}>On this page</p>
              <ul className={styles.tocList}>
                {headings.map((h) => (
                  <li key={h.id}>
                    <a
                      href={`#${h.id}`}
                      className={[styles.tocLink, h.level === 3 ? styles.tocSub : ''].filter(Boolean).join(' ')}
                    >
                      {h.text}
                    </a>
                  </li>
                ))}
              </ul>
            </Card>
          </aside>
        )}

        <Card>
          <MarkdownDoc markdown={activeGuide.markdown} />
        </Card>
      </div>
    </div>
  )
}
