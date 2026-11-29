/** The Overview's single-series trend line (platform audit Phase 2a). */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { TrendChart } from './TrendChart'

const points = [
  { date: '2026-11-26', value: 10 },
  { date: '2026-11-27', value: 30 },
  { date: '2026-11-28', value: 20 },
]

describe('TrendChart', () => {
  it('heads with the total and the latest day', () => {
    render(<TrendChart title="API calls" points={points} />)
    expect(screen.getByText('Total 60')).toBeInTheDocument()
    expect(screen.getByText(/: 20$/, { selector: 'div' })).toBeInTheDocument()
  })

  it('can show an average instead', () => {
    render(<TrendChart title="Tenants active" points={points} summary="average" />)
    expect(screen.getByText('Average 20')).toBeInTheDocument()
  })

  it('steps through the days with the arrow keys', () => {
    render(<TrendChart title="API calls" points={points} />)
    const chart = screen.getByRole('img', { name: 'API calls, 3 days' })
    fireEvent.keyDown(chart, { key: 'ArrowLeft' })
    expect(screen.getByText(/: 30$/, { selector: 'div' })).toBeInTheDocument()
  })

  it('keeps the numbers readable without the drawing', () => {
    render(<TrendChart title="API calls" points={points} />)
    expect(screen.getByRole('list', { name: 'API calls by day' })).toHaveTextContent('2026-11-27: 30')
  })

  it('says when there is nothing yet', () => {
    render(<TrendChart title="API calls" points={[]} />)
    expect(screen.getByText('No data yet')).toBeInTheDocument()
  })
})
