/**
 * How a tenant's customers pay: instant bank transfer (a DVA) or card, both through Paystack so ODUM's fee is never
 * bypassed (owner's decision 2026-12-06). Normal bank transfer to the tenant's own account is retired.
 *
 * Every plan can use ODUM's DVA by connecting a payout account (Option S1). Enterprise can instead connect its own
 * Paystack key (Option E1). One replaces the other; neither can be disconnected, only replaced, so customers always
 * have a way to pay once it is set up. A key saved on Enterprise stops working when the tenant leaves Enterprise
 * (`accepting_payments` false): the page then asks for a payout account so ODUM's DVA takes over.
 *
 * The key is never shown (GET /v1/tenant/config returns only last4).
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { configApi, type NigerianBank, type PaystackConfig } from '../../api/tenantManagement'
import { Banner, Button, Card, Field, Icon, Mono, PageSkeleton, Select } from '../../design/components'
import { useTenantConfig } from '../../hooks/useConfig'
import { useSeedOnce } from '../../hooks/useSeedOnce'
import { formatNgn } from '../../lib/format'
import { SectionHead } from '../../shell/SectionHead'
import { FeatureGate } from '../../shell/FeatureGate'
import styles from './PaymentGatewayConfig.module.css'
import { toast } from '../../design/toast'
import { PageHeader } from '../../shell/PageHeader'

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
}: {
  config: PaystackConfig | null
  onConfigured: (next: PaystackConfig) => void
}): JSX.Element {
  const [banks, setBanks] = useState<NigerianBank[]>(DEFAULT_BANKS)
  const [selectedBankCode, setSelectedBankCode] = useState<string | null>(null)
  const [accountNumber, setAccountNumber] = useState('')
  const [saving, setSaving] = useState(false)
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
        <Button variant="primary" loading={saving} disabled={!validNuban} onClick={() => void handleSavePayout()}>
          {isManaged ? 'Update payout account' : 'Connect payout account'}
        </Button>
      </div>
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

  if (loading) return <PageSkeleton kind="form" label="Loading the page" />

  const byoConnected = config?.enabled === true && config?.mode !== 'odum_managed'
  // Customers can pay only by DVA or card, so until one of them works they cannot pay at all.
  const accepting = config?.enabled === true && config.accepting_payments !== false

  return (
    <div>
      <PageHeader
        title="Payments"
        meta="Customers pay by instant bank transfer or card. Set up ODUM's instant transfer, or on Enterprise your own Paystack."
      />
      {byoConnected && config?.accepting_payments === false ? (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error" title="Your customers can't pay right now">
            Your plan no longer includes your own Paystack account. Connect a payout account below so your customers can
            pay by instant bank transfer and card again.
          </Banner>
        </div>
      ) : (
        !accepting && (
          <div style={{ marginBottom: 'var(--space-4)' }}>
            <Banner variant="warning" title="Your customers can't pay yet">
              Connect a payout account below. Your customers then pay by instant bank transfer or card, and each payment
              is confirmed automatically.
            </Banner>
          </div>
        )
      )}
      {saveError && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error">{saveError}</Banner>
        </div>
      )}

      <ManagedPayoutCard
        config={config}
        onConfigured={(next) => {
          setConfig(next)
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
          title="Your own Paystack account"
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

      </FeatureGate>

    </div>
  )
}
