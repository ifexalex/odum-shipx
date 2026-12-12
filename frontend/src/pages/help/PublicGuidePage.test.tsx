import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { PublicGuidePage } from './PublicGuidePage'

describe('PublicGuidePage (/guide)', () => {
  it('renders the public ShipX product overview without internal platform-admin secrets', () => {
    render(
      <MemoryRouter>
        <PublicGuidePage />
      </MemoryRouter>,
    )

    expect(screen.getByRole('heading', { name: /Welcome to ShipX/i })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /End-to-End Cargo Lifecycle/i })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /Getting Started Checklist/i })).toBeInTheDocument()
    expect(screen.queryByText(/platform_admin/i)).not.toBeInTheDocument()
  })

  it('supports instant search and Print / Save PDF', async () => {
    const printSpy = vi.spyOn(window, 'print').mockImplementation(() => {})
    const user = userEvent.setup()

    render(
      <MemoryRouter>
        <PublicGuidePage />
      </MemoryRouter>,
    )

    await user.type(screen.getByLabelText(/Search user guide/i), 'Paystack')
    expect(screen.getAllByText(/Invoicing|Getting Started|End-to-End/i).length).toBeGreaterThan(0)

    await user.click(screen.getByRole('button', { name: /Print \/ Save PDF/i }))
    expect(printSpy).toHaveBeenCalledTimes(1)
    printSpy.mockRestore()
  })
})
