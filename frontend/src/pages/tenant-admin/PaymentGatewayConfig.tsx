/**
 * Multi-tenant Paystack config (2026-07-19) — each tenant connects their own
 * Paystack secret key so customer online payments land directly in their own
 * account. There is no platform-wide key anywhere in the system; a tenant
 * who hasn't connected one yet simply doesn't offer "Pay online" — bank
 * transfer remains available regardless (see MyBillingDetail.tsx).
 *
 * Modelled closely on WebhookConfig.tsx: masked status display, a
 * password-type input for a new key (never prefilled with the real value —
 * GET /v1/tenant/config only ever returns last4), Save + Test-connection +
 * Disconnect actions.
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { configApi, type BankTransferConfig, type NigerianBank, type PaystackConfig } from '../../api/tenantManagement'
import { Banner, Button, Card, ConfirmDialog, Field, Icon, Mono, PageSkeleton, Select } from '../../design/components'
import { useTenantConfig } from '../../hooks/useConfig'
import { useSeedOnce } from '../../hooks/useSeedOnce'
import { formatNgn } from '../../lib/format'
import { SectionHead } from '../../shell/SectionHead'
import { FeatureGate } from '../../shell/FeatureGate'
import styles from './PaymentGatewayConfig.module.css'
import { toast } from '../../design/toast'
import { PageHeader } from '../../shell/PageHeader'

const EMPTY_BANK_FORM = { bank_name: '', account_name: '', account_number: '', sort_code: '', instructions: '' }

/**
 * Ground-truth gap found live: MyBillingDetail.tsx's "Manual bank transfer"
 * panel used to show one hardcoded bank account to every tenant's customers
 * — a real money-misdirection risk, not just an ambiguity. This is the
 * tenant-admin side of making it a real per-tenant setting.
 */
// `initial` is the saved value the page has just read (it renders this panel only once that read has finished), so the
// panel starts from it and needs no request of its own: the two panels used to fetch the same config separately.
function BankTransferSettings({ initial }: { initial: BankTransferConfig | null }): JSX.Element {
  const [config, setConfig] = useState<BankTransferConfig | null>(initial)
  const [form, setForm] = useState(
    initial
      ? {
          bank_name: initial.bank_name,
          account_name: initial.account_name,
          account_number: initial.account_number,
          sort_code: initial.sort_code ?? '',
          instructions: initial.instructions ?? '',
        }
      : EMPTY_BANK_FORM,
  )
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)

  const canSave = form.bank_name.trim() && form.account_name.trim() && form.account_number.trim()

  async function handleSave(): Promise<void> {
    if (!canSave) return
    setSaving(true)
    setSaveError(null)
    try {
      const updated = await configApi.updateConfig({
        bank_transfer_config: {
          bank_name: form.bank_name.trim(),
          account_name: form.account_name.trim(),
          account_number: form.account_number.trim(),
          sort_code: form.sort_code.trim() || null,
          instructions: form.instructions.trim() || null,
        },
      })
      setConfig(updated.bank_transfer_config ?? null)
      toast.success('Bank details saved', 'Customers paying by transfer see the new account.')
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : 'Could not save these bank details.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card padding="large" style={{ marginBottom: 'var(--space-4)' }}>
      <SectionHead
        title="Manual bank transfer"
        sub="Shown to your customers when they choose to pay by bank transfer. Get this right — it's where their money goes."
        action={
          <span className={config ? styles.badgeLive : styles.badgeUnconfigured}>
            {config ? 'Configured' : 'Not set'}
          </span>
        }
      />
      {!config && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="warning" title="No bank account configured">
            Until you save one, customers who choose "Manual bank transfer" won't be shown any account
            details — that option is effectively unusable for them.
          </Banner>
        </div>
      )}
      {saveError && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error">{saveError}</Banner>
        </div>
      )}
      <div className={styles.bankGrid}>
        <Field
          label="Bank name"
          name="bank_name"
          required
          value={form.bank_name}
          onChange={(e) => setForm({ ...form, bank_name: e.target.value })}
        />
        <Field
          label="Account name"
          name="account_name"
          required
          value={form.account_name}
          onChange={(e) => setForm({ ...form, account_name: e.target.value })}
        />
        <Field
          label="Account number"
          name="account_number"
          required
          value={form.account_number}
          onChange={(e) => setForm({ ...form, account_number: e.target.value })}
        />
        <Field
          label="Sort code"
          name="sort_code"
          optional
          value={form.sort_code}
          onChange={(e) => setForm({ ...form, sort_code: e.target.value })}
        />
      </div>
      <div style={{ marginTop: 'var(--space-4)' }}>
        <Field
          label="Extra instructions"
          name="instructions"
          multiline
          optional
          placeholder="e.g. Use your invoice number as the payment description"
          value={form.instructions}
          onChange={(e) => setForm({ ...form, instructions: e.target.value })}
        />
      </div>
      <div className={styles.footer}>
        <Button variant="primary" loading={saving} disabled={!canSave} onClick={() => void handleSave()}>
          Save bank details
        </Button>
      </div>
    </Card>
  )
}

const KEY_PATTERN = /^sk_(test|live)_[A-Za-z0-9]{20,}$/

const DEFAULT_BANKS: NigerianBank[] = [
  { name: 'Access Bank', code: '044' },
  { name: 'Fidelity Bank', code: '070' },
  { name: 'First Bank of Nigeria', code: '011' },
  { name: 'Guaranty Trust Bank', code: '058' },
  { name: 'Kuda Bank', code: '50211' },
  { name: 'Moniepoint MFB', code: '50515' },
  { name: 'OPay Digital Services', code: '999992' },
  { name: 'Stanbic IBTC Bank', code: '221' },
  { name: 'Sterling Bank', code: '232' },
  { name: 'United Bank For Africa', code: '033' },
  { name: 'Wema Bank', code: '035' },
  { name: 'Zenith Bank', code: '057' },
]

function ManagedPayoutCard({
  config,
  onConfigured,
  onDisconnected,
}: {
  config: PaystackConfig | null
  onConfigured: (next: PaystackConfig) => void
  onDisconnected: () => void
}): JSX.Element {
  const [banks, setBanks] = useState<NigerianBank[]>(DEFAULT_BANKS)
  const [selectedBankCode, setSelectedBankCode] = useState<string | null>(null)
  const [accountNumber, setAccountNumber] = useState('')
  const [saving, setSaving] = useState(false)
  const [disconnecting, setDisconnecting] = useState(false)
  const [showDisconnectConfirm, setShowDisconnectConfirm] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const isManaged = config?.enabled === true && config?.mode === 'odum_managed'
  const bankCode = selectedBankCode ?? config?.bank_code ?? '058'
  const validNuban = /^\d{10}$/.test(accountNumber.trim())

  async function loadBanksIfNeeded(): Promise<void> {
    try {
      const list = await configApi.listNigerianBanks()
      if (Array.isArray(list) && list.length > 0) setBanks(list)
    } catch {
      // Fallback list already loaded
    }
  }

  async function handleSavePayout(): Promise<void> {
    if (!validNuban || !bankCode) return
    setSaving(true)
    setError(null)
    const bankName = banks.find((b) => b.code === bankCode)?.name ?? bankCode
    try {
      const updated = await configApi.savePayoutAccount({
        bank_code: bankCode,
        bank_name: bankName,
        account_number: accountNumber.trim(),
      })
      onConfigured(updated)
      setAccountNumber('')
      toast.success('Payout account connected', 'Instant verified DVA transfers are now active.')
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not verify payout bank account.')
    } finally {
      setSaving(false)
    }
  }

  async function handleDisconnectPayout(): Promise<void> {
    setDisconnecting(true)
    setError(null)
    try {
      await configApi.deletePaystackConfig()
      toast.success('Payout account disconnected')
      setShowDisconnectConfirm(false)
      onDisconnected()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not disconnect payout account.')
    } finally {
      setDisconnecting(false)
    }
  }

  return (
    <Card padding="large" style={{ marginBottom: 'var(--space-4)' }}>
      <SectionHead
        title="Instant Verified Bank Transfer (ODUM-Managed DVA)"
        sub="1-step bank setup: importers pay into a dedicated virtual account and receive their QR Release Note automatically. Zero Paystack KYC required."
        action={
          isManaged ? (
            <span className={styles.badgeLive}>Active</span>
          ) : (
            <span className={styles.badgeUnconfigured}>Not set</span>
          )
        }
      />
      {isManaged && (
        <div className={styles.statusRow}>
          <Icon name="check" size={15} color="var(--color-primary)" />
          <span>
            {config?.bank_name} · {config?.account_name} · <Mono>••••{config?.account_number_last4}</Mono>
          </span>
        </div>
      )}
      {error && (
        <div style={{ marginTop: 'var(--space-3)' }}>
          <Banner variant="error">{error}</Banner>
        </div>
      )}
      <div className={styles.bankGrid} style={{ marginTop: 'var(--space-4)' }}>
        <Select
          label="Settlement bank"
          name="payout_bank_code"
          value={bankCode}
          onFocus={() => void loadBanksIfNeeded()}
          onChange={(e) => setSelectedBankCode(e.target.value)}
          options={banks.map((b) => ({ value: b.code, label: b.name }))}
        />
        <Field
          label="10-digit NUBAN account number"
          name="payout_account_number"
          placeholder="0123456789"
          value={accountNumber}
          onChange={(e) => setAccountNumber(e.target.value)}
          error={accountNumber.length > 0 && !validNuban ? 'Must be a 10-digit NUBAN.' : undefined}
        />
      </div>
      <div className={styles.footer}>
        {isManaged && (
          <Button variant="danger-ghost" onClick={() => setShowDisconnectConfirm(true)}>
            Disconnect payout account
          </Button>
        )}
        <Button variant="primary" loading={saving} disabled={!validNuban} onClick={() => void handleSavePayout()}>
          {isManaged ? 'Update payout account' : 'Connect payout account'}
        </Button>
      </div>
      <ConfirmDialog
        open={showDisconnectConfirm}
        title="Disconnect payout account"
        confirmLabel="Disconnect"
        undo="You can reconnect a payout bank account at any time. Manual bank transfer stays available."
        busy={disconnecting}
        onConfirm={() => void handleDisconnectPayout()}
        onCancel={() => setShowDisconnectConfirm(false)}
      >
        Instant verified DVA transfers will be disabled immediately. Customers will only see manual bank transfer until you reconnect.
      </ConfirmDialog>
    </Card>
  )
}

export function PaymentGatewayConfig(): JSX.Element {
  const [config, setConfig] = useState<PaystackConfig | null>(null)
  const tenantConfig = useTenantConfig({ freshOnOpen: true })
  const loading = !tenantConfig.isFetchedAfterMount && !tenantConfig.isError

  const [newKey, setNewKey] = useState('')
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)

  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<{ success: boolean; message: string } | null>(null)

  const [disconnecting, setDisconnecting] = useState(false)
  const [showDisconnectConfirm, setShowDisconnectConfirm] = useState(false)

  useSeedOnce(tenantConfig, (res) => setConfig(res.paystack_config ?? null))

  const keyValid = newKey.length === 0 || KEY_PATTERN.test(newKey)

  async function handleSave(): Promise<void> {
    if (!KEY_PATTERN.test(newKey)) return
    setSaving(true)
    setSaveError(null)
    setTestResult(null)
    try {
      const updated = await configApi.updatePaystackConfig(newKey)
      setConfig(updated)
      setNewKey('')
      toast.success('Paystack key saved', 'Online payments use the new key.')
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : 'Could not save this key.')
    } finally {
      setSaving(false)
    }
  }

  async function handleTest(): Promise<void> {
    setTesting(true)
    setTestResult(null)
    try {
      const result = await configApi.testPaystackConnection()
      setTestResult({ success: true, message: `Connected — Paystack accepted the key (${result.environment} mode).` })
    } catch (err) {
      setTestResult({
        success: false,
        message: err instanceof ApiError ? err.message : 'Could not reach Paystack.',
      })
    } finally {
      setTesting(false)
    }
  }

  async function handleDisconnect(): Promise<void> {
    setDisconnecting(true)
    try {
      await configApi.deletePaystackConfig()
      toast.success('Paystack disconnected')
      setConfig(null)
      setTestResult(null)
      setShowDisconnectConfirm(false)
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : 'Could not disconnect Paystack.')
    } finally {
      setDisconnecting(false)
    }
  }

  if (loading) return <PageSkeleton kind="form" label="Loading the page" />

  const byoConnected = config?.enabled === true && config?.mode !== 'odum_managed'

  return (
    <div>
      <PageHeader
        title="Payments"
        meta="Bank transfer details for customer payments, plus optional instant online payment via Paystack."
      />
      {saveError && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error">{saveError}</Banner>
        </div>
      )}

      <BankTransferSettings initial={tenantConfig.data?.bank_transfer_config ?? null} />

      <ManagedPayoutCard
        config={config}
        onConfigured={(next) => {
          setConfig(next)
          setTestResult(null)
        }}
        onDisconnected={() => {
          setConfig(null)
          setTestResult(null)
        }}
      />

      <FeatureGate
        feature="byo_paystack"
        requiredTier="enterprise"
        title="Bring Your Own Paystack (BYO-Paystack)"
        description="Starter and Business plans use ODUM-Managed Paystack DVAs for instant payment verification and automatic QR release notes. Upgrade to Enterprise to connect your own Paystack secret key, display your own legal merchant name on transfer receipts, and settle directly in your own Paystack dashboard."
        benefits={[
          'Connect your own sk_live_... secret key',
          'Direct settlement into your corporate Paystack treasury',
          'Your own legal merchant name on customer bank receipts',
        ]}
      >
      <Card padding="large" style={{ marginBottom: 'var(--space-4)' }}>
        <SectionHead
          title="Paystack (optional online checkout)"
          sub="Customer payments go straight to your own Paystack account — ShipX never holds or touches your funds."
          action={
            byoConnected ? (
              <span className={config?.environment === 'live' ? styles.badgeLive : styles.badgeTest}>
                {config?.environment === 'live' ? 'Live mode' : 'Test mode'}
              </span>
            ) : (
              <span className={styles.badgeUnconfigured}>Not connected</span>
            )
          }
        />

        {byoConnected && (
          <div className={styles.statusRow}>
            <Icon name="shield" size={15} color="var(--color-ink-4)" />
            <Mono color="var(--color-ink-2)">sk_{config?.environment}_••••••••••••••••{config?.last4}</Mono>
            <Button variant="secondary" size="sm" loading={testing} onClick={() => void handleTest()}>
              Test connection
            </Button>
          </div>
        )}

        {byoConnected && config?.odum_subaccount_code && (
          <div className={styles.statusRow} style={{ marginTop: 'var(--space-2)' }}>
            <Icon name="check" size={15} color="var(--color-primary)" />
            <span>
              ODUM split active · {formatNgn(Number(config.odum_flat_fee_ngn ?? '1200'))}/transfer (
              <Mono>{config.odum_subaccount_code}</Mono>)
            </span>
          </div>
        )}

        {testResult && (
          <div style={{ marginTop: 'var(--space-3)' }}>
            <Banner variant={testResult.success ? 'success' : 'error'}>{testResult.message}</Banner>
          </div>
        )}

        <div style={{ marginTop: 'var(--space-4)' }}>
          <Field
            label={byoConnected ? 'Replace secret key' : 'Secret key'}
            name="secret_key"
            type="password"
            icon="shield"
            placeholder="sk_test_••••••••••••••••••••••••••••"
            value={newKey}
            onChange={(e) => setNewKey(e.target.value)}
            helper={
              newKey.length > 0 && !keyValid
                ? 'Must look like sk_test_… or sk_live_… from your Paystack dashboard.'
                : 'From your Paystack dashboard → Settings → API Keys & Webhooks. Never shared, never logged.'
            }
            error={newKey.length > 0 && !keyValid ? 'Invalid key format.' : undefined}
          />
        </div>

        <div className={styles.footer}>
          {byoConnected && (
            <Button variant="danger-ghost" onClick={() => setShowDisconnectConfirm(true)}>
              Disconnect
            </Button>
          )}
          <Button
            variant="primary"
            loading={saving}
            disabled={newKey.length === 0 || !keyValid}
            onClick={() => void handleSave()}
          >
            {byoConnected ? 'Replace key' : 'Connect Paystack'}
          </Button>
        </div>
      </Card>

      {!byoConnected && (
        <Banner variant="info" title="Online payment is unavailable until you connect a key">
          Customers can still pay by bank transfer in the meantime — connecting Paystack just adds the
          instant card/transfer/USSD option.
        </Banner>
      )}
      </FeatureGate>

      <ConfirmDialog
        open={showDisconnectConfirm}
        title="Disconnect Paystack"
        confirmLabel="Disconnect"
        undo="You can reconnect a Paystack key at any time. Bank transfer stays available."
        busy={disconnecting}
        onConfirm={() => void handleDisconnect()}
        onCancel={() => setShowDisconnectConfirm(false)}
      >
        Online payment will stop working immediately. Customers won&apos;t see the &quot;Pay online&quot; option until you reconnect a key.
      </ConfirmDialog>
    </div>
  )
}
