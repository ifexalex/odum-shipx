/**
 * A small single-series trend line: one metric per day (platform Overview, platform audit Phase 2a).
 *
 * One series, so no legend: the title names it. A 2px line in the primary token, a recessive baseline, the latest value
 * and the period total in the header, and a crosshair with a tooltip on hover or keyboard focus. A visually hidden
 * list carries the same numbers for screen readers. Colours come from design tokens, so dark mode follows the theme.
 */
import { useId, useState, type JSX, type KeyboardEvent, type MouseEvent } from 'react'
import { formatCount, formatDate } from '../lib/format'

export interface TrendPoint {
  date: string
  value: number
}

interface TrendChartProps {
  title: string
  points: TrendPoint[]
  /** How the header and tooltip print a value; defaults to a grouped integer. */
  format?: (value: number) => string
  /** "Total" for counts that add up (API calls); "Average" for levels (active tenants). */
  summary?: 'total' | 'average'
}

const WIDTH = 320
const HEIGHT = 72
const PAD = 4

function shortDate(iso: string): string {
  return formatDate(iso, 'short')
}

export function TrendChart({ title, points, format = formatCount, summary = 'total' }: TrendChartProps): JSX.Element {
  const [hover, setHover] = useState<number | null>(null)
  const tableId = useId()
  const values = points.map((p) => p.value)
  const max = Math.max(1, ...values)
  const total = values.reduce((a, b) => a + b, 0)
  const headline = summary === 'total' ? total : points.length ? Math.round(total / points.length) : 0
  const step = points.length > 1 ? (WIDTH - PAD * 2) / (points.length - 1) : 0
  const x = (i: number): number => PAD + i * step
  const y = (v: number): number => HEIGHT - PAD - (v / max) * (HEIGHT - PAD * 2)
  const path = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join(' ')
  const active = hover ?? null
  const shown = active != null ? points[active] : points[points.length - 1]

  function pick(event: MouseEvent<SVGSVGElement>): void {
    const rect = event.currentTarget.getBoundingClientRect()
    const ratio = (event.clientX - rect.left) / rect.width
    setHover(Math.max(0, Math.min(points.length - 1, Math.round(ratio * (points.length - 1)))))
  }

  function handleKey(event: KeyboardEvent<SVGSVGElement>): void {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    const from = hover ?? points.length - 1
    setHover(Math.max(0, Math.min(points.length - 1, from + (event.key === 'ArrowRight' ? 1 : -1))))
  }

  return (
    <figure style={{ margin: 0 }}>
      <figcaption style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 'var(--space-2)' }}>
        <span style={{ fontSize: 'var(--text-sm)', fontWeight: 600, color: 'var(--color-ink)' }}>{title}</span>
        <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
          {summary === 'total' ? 'Total' : 'Average'} {format(headline)}
        </span>
      </figcaption>
      <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', minHeight: '1.4em' }} aria-live="polite">
        {shown ? `${shortDate(shown.date)}: ${format(shown.value)}` : 'No data yet'}
      </div>
      <svg
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        width="100%"
        height={HEIGHT}
        preserveAspectRatio="none"
        role="img"
        aria-label={`${title}, ${points.length} days`}
        aria-describedby={tableId}
        tabIndex={0}
        onMouseMove={pick}
        onMouseLeave={() => setHover(null)}
        onKeyDown={handleKey}
        onBlur={() => setHover(null)}
        style={{ display: 'block', cursor: 'crosshair', outlineOffset: 2 }}
      >
        <line x1={PAD} x2={WIDTH - PAD} y1={HEIGHT - PAD} y2={HEIGHT - PAD} stroke="var(--color-line-soft)" strokeWidth={1} />
        {points.length > 1 && (
          <path d={path} fill="none" stroke="var(--color-primary)" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
        )}
        {active != null && points[active] && (
          <>
            <line x1={x(active)} x2={x(active)} y1={PAD} y2={HEIGHT - PAD} stroke="var(--color-ink-4)" strokeWidth={1} vectorEffect="non-scaling-stroke" />
            <circle cx={x(active)} cy={y(points[active].value)} r={4} fill="var(--color-primary)" stroke="var(--color-surface)" strokeWidth={2} vectorEffect="non-scaling-stroke" />
          </>
        )}
      </svg>
      {/* The same numbers for screen readers (a list, not a table: tables are built with the Table component). */}
      <ul id={tableId} aria-label={`${title} by day`} style={{ position: 'absolute', width: 1, height: 1, overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap', margin: 0, padding: 0 }}>
        {points.map((p) => (
          <li key={p.date}>
            {p.date}: {p.value}
          </li>
        ))}
      </ul>
    </figure>
  )
}
