import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { manifestApi, type ManifestCustomerDetail as ManifestCustomerDetailData } from '../../api/manifest'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
import type { Session, UserRole } from '../../auth/types'
import { withQuery } from '../../test/queryWrapper'
import { ManifestCustomerDetail } from './ManifestCustomerDetail'

vi.mock('../../api/manifest', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/manifest')>()
  return {
    ...actual,
    manifestApi: {
      ...actual.manifestApi,
      getCustomer: vi.fn(),
      pdf: vi.fn(),
    },
  }
})

function makeContext(role: UserRole = 'nigeria_office_staff'): SessionContextValue {
  const session: Session = {
    tenantId: 't1',
    userId: 'u1',
    name: null,
    role,
    roles: [role],
    isPlatformAdmin: false,
    impersonatedBy: null,
    sessionId: null,
    readOnly: false,
    expiresAt: Date.now() + 60_000,
    tokenType: 'cognito',
  }
  return {
    session,
    status: 'authenticated',
    login: vi.fn(),
    logout: vi.fn(),
    startImpersonation: vi.fn(),
    exitImpersonation: vi.fn(),
    refreshNow: vi.fn(),
    setActiveRole: vi.fn(),
  }
}

function customerDetailStub(
  overrides: Partial<ManifestCustomerDetailData> = {},
): ManifestCustomerDetailData {
  return {
    manifest_id: 'mf1',
    container_id: 'c1',
    container_number: 'HLBU9384712',
    container_status: 'at_warehouse',
    verification_status: 'verified',
    customer_id: 'cust1',
    customer_name: 'Christopher Okonkwo',
    customer_phone: '+2348022222222',
    packing_list_count: 2,
    carton_count: 4,
    total_cbm: '1.400',
    total_weight_kg: '60.0',
    package_mix: { carton: 4 },
    packing_lists: [
      {
        id: 'pl1',
        reference: 'PL-001',
        supplier_name: 'Shenzhen Electronics',
        status: 'approved',
        carton_count: 2,
        total_cbm: '0.650',
        total_weight_kg: '30.0',
        created_at: '2026-07-01T10:00:00Z',
      },
      {
        id: 'pl2',
        reference: 'PL-002',
        supplier_name: 'Guangzhou Audio',
        status: 'approved',
        carton_count: 2,
        total_cbm: '0.750',
        total_weight_kg: '30.0',
        created_at: '2026-07-02T10:00:00Z',
      },
    ],
    items: [
      {
        id: 'i1',
        packing_list_id: 'pl1',
        packing_list_reference: 'PL-001',
        carton_tag: 'SHX-001',
        tracking_code: 'TRK-001',
        description: 'Phone Chargers',
        package_unit: 'carton',
        quantity: 2,
        length_cm: 50,
        width_cm: 40,
        height_cm: 30,
        cbm: '0.650',
        weight_dispatch_kg: '29.5',
        weight_actual_kg: '30.0',
        received_date: '2026-07-01',
        loading_date: '2026-07-03',
      },
      {
        id: 'i2',
        packing_list_id: 'pl2',
        packing_list_reference: 'PL-002',
        carton_tag: 'SHX-002',
        tracking_code: 'TRK-002',
        description: 'Bluetooth Speakers',
        package_unit: 'carton',
        quantity: 2,
        length_cm: 60,
        width_cm: 40,
        height_cm: 35,
        cbm: '0.750',
        weight_dispatch_kg: '30.0',
        weight_actual_kg: '30.0',
        received_date: '2026-07-02',
        loading_date: '2026-07-03',
      },
    ],
    missing_items: [],
    ...overrides,
  }
}

function renderPage() {
  return render(
    withQuery(
      <SessionContext.Provider value={makeContext()}>
        <MemoryRouter initialEntries={['/manifests/mf1/customers/cust1']}>
          <Routes>
            <Route path="/manifests/:id/customers/:customerId" element={<ManifestCustomerDetail />} />
          </Routes>
        </MemoryRouter>
      </SessionContext.Provider>,
    ),
  )
}

describe('ManifestCustomerDetail', () => {
  beforeEach(() => {
    vi.mocked(manifestApi.getCustomer).mockReset()
    vi.mocked(manifestApi.pdf).mockReset()
  })

  it('combines items from all of the customer packing lists in the container', async () => {
    vi.mocked(manifestApi.getCustomer).mockResolvedValue(customerDetailStub())
    renderPage()

    expect(await screen.findByRole('heading', { name: 'Christopher Okonkwo' })).toBeInTheDocument()
    expect(screen.getByText('Phone Chargers')).toBeInTheDocument()
    expect(screen.getByText('Bluetooth Speakers')).toBeInTheDocument()
    expect(screen.getByText('Combined items (2)')).toBeInTheDocument()
    expect(screen.getByText('Included packing lists (2)')).toBeInTheDocument()
    expect(screen.getByText('Shenzhen Electronics')).toBeInTheDocument()
    expect(screen.getByText('Guangzhou Audio')).toBeInTheDocument()
  })

  it('downloads a single-customer combined offload PDF', async () => {
    vi.mocked(manifestApi.getCustomer).mockResolvedValue(customerDetailStub())
    vi.mocked(manifestApi.pdf).mockResolvedValue(undefined)
    renderPage()

    const downloadBtn = await screen.findByRole('button', { name: /Download offload PDF/i })
    await userEvent.click(downloadBtn)

    await waitFor(() =>
      expect(manifestApi.pdf).toHaveBeenCalledWith('mf1', {
        variant: 'offload',
        customerId: 'cust1',
      }),
    )
  })

  it('renders missing cartons reported for this customer when present', async () => {
    vi.mocked(manifestApi.getCustomer).mockResolvedValue(
      customerDetailStub({
        missing_items: [
          {
            id: 'mi-1',
            customer_id: 'cust1',
            carton_tags: ['SHX-001'],
            description: 'Missing at Lagos warehouse',
            status: 'investigating',
          },
        ],
      }),
    )
    renderPage()

    expect(await screen.findByText('Missing cartons reported')).toBeInTheDocument()
    expect(screen.getByText('Missing at Lagos warehouse')).toBeInTheDocument()
  })
})
