import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import * as rnModule from '../../api/releaseNotes'
import { AllowUnpaidStorageModal } from './AllowUnpaidStorageModal'

const NOTE = {
  id: 'rn-1',
  reference_number: 'ACME-RN-1',
  unpaid_storage_ngn: '2000.00',
} as rnModule.ReleaseNote

describe('AllowUnpaidStorageModal (journey audit JD-4)', () => {
  it('states the unpaid storage and that the allowance covers only today', () => {
    render(<AllowUnpaidStorageModal note={NOTE} onCancel={vi.fn()} onAllowed={vi.fn()} />)
    expect(screen.getByText(/of storage fees on the invoice for/)).toHaveTextContent('2,000')
    expect(screen.getByText(/the pickup stops again/)).toBeInTheDocument()
  })

  it('needs a reason before it calls the server', async () => {
    const allow = vi.spyOn(rnModule.releaseNotesApi, 'allowUnpaidStorage')
    render(<AllowUnpaidStorageModal note={NOTE} onCancel={vi.fn()} onAllowed={vi.fn()} />)
    await userEvent.type(screen.getByRole('textbox'), '   ')
    await userEvent.click(screen.getByRole('button', { name: 'Allow pickup' }))
    expect(await screen.findByText(/Say why the goods may go/)).toBeInTheDocument()
    expect(allow).not.toHaveBeenCalled()
  })

  it('sends the trimmed reason and hands back the updated note', async () => {
    const updated = { ...NOTE, pickup_blocked_by_storage: false }
    vi.spyOn(rnModule.releaseNotesApi, 'allowUnpaidStorage').mockResolvedValue(updated)
    const onAllowed = vi.fn()
    render(<AllowUnpaidStorageModal note={NOTE} onCancel={vi.fn()} onAllowed={onAllowed} />)
    await userEvent.type(screen.getByRole('textbox'), '  Paying at the counter ')
    await userEvent.click(screen.getByRole('button', { name: 'Allow pickup' }))
    await waitFor(() => expect(onAllowed).toHaveBeenCalledWith(updated))
    expect(rnModule.releaseNotesApi.allowUnpaidStorage).toHaveBeenCalledWith('rn-1', 'Paying at the counter')
  })

  it('shows why the server refused', async () => {
    vi.spyOn(rnModule.releaseNotesApi, 'allowUnpaidStorage').mockRejectedValue(
      new ApiError(
        {
          type: 'about:blank',
          title: 'Unprocessable Entity',
          status: 422,
          detail: 'No storage fees are unpaid on this invoice, so the pickup needs no allowance.',
          error_code: 'BUSINESS_RULE_VIOLATION',
          rule_id: 'NO_UNPAID_STORAGE',
        },
        null,
      ),
    )
    render(<AllowUnpaidStorageModal note={NOTE} onCancel={vi.fn()} onAllowed={vi.fn()} />)
    await userEvent.type(screen.getByRole('textbox'), 'Paid at the counter')
    await userEvent.click(screen.getByRole('button', { name: 'Allow pickup' }))
    expect(await screen.findByText(/needs no allowance/)).toBeInTheDocument()
  })
})
