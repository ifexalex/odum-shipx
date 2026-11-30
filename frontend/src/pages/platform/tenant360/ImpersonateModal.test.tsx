/** Starting a support session needs a reason (platform audit Phase 3c, C-23, decision D5). */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ImpersonateModal } from './ImpersonateModal'

describe('ImpersonateModal', () => {
  it('needs a reason, and passes the optional ticket', async () => {
    const onStart = vi.fn()
    render(<ImpersonateModal tenantName="Acme Logistics" busy={false} onStart={onStart} onClose={vi.fn()} />)
    const start = screen.getByRole('button', { name: 'Start support session' })
    expect(start).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Reason'), '  Invoice missing  ')
    await userEvent.click(start)
    expect(onStart).toHaveBeenLastCalledWith('Invoice missing', undefined)
    await userEvent.type(screen.getByLabelText(/Support ticket/), 'ZD-41')
    await userEvent.click(start)
    expect(onStart).toHaveBeenLastCalledWith('Invoice missing', 'ZD-41')
  })
})
