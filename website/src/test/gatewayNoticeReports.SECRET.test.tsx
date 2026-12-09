/**
 * Notices whose failed call can carry a secret must NOT pass that call's report.
 *
 * Each case below drives one notice's gateway failure on the real component and
 * checks the notice the person sees renders with `report` undefined: the report
 * would hand the request or answer (a token, a vault value, a device sign-in
 * code, a QR pairing code) to the agent hand-off.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { ApiError, api, type SlackConfigData, type SlackManifestStatus } from '../api/client'
import { i18nT } from '../i18n/t'
import { renderWithProviders, createConnectedTestStore } from './helpers'
import { gatewayFailure, lastNotice, resetSeenNotices } from './noticeReportProbe'

vi.mock('../components/ErrorNotice', async (importOriginal) =>
  (await import('./noticeReportProbe')).probeErrorNotice(await importOriginal()))
// SettingsSubNav measures its container; a wide one keeps the Secrets panel in
// its two-pane layout, where the rail and the selected pane are both on screen.
vi.mock('../hooks/useContainerWidth', () => ({ useContainerWidth: () => [{ current: null }, 1200] }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false, useIsNarrowViewport: () => false }))
vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn(async () => true),
  copyWithOutcome: vi.fn(async () => 'copied'),
}))

import { SecretsPanel } from '../pages/settings/SecretsPanel'
import { SlackSetupWizard } from '../pages/settings/SlackSetupWizard'
import { WhatsAppPanel } from '../pages/settings/WhatsAppPanel'
import { WeixinPanel } from '../pages/settings/WeixinPanel'
import McpCustomServerModal from '../components/McpCustomServerModal'
import McpRowSignIn from '../pages/overview/McpRowSignIn'
import { DecisionsHostedKeyField } from '../pages/settings/DecisionsHostedKeyField'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { DeepSeekKeyCard } from '../pages/developer/DeepSeekKeyCard'
import { StrandsSetupCard } from '../pages/developer/StrandsSetupCard'

/** Three failed QR polls at 1.5 s each, plus the start: past waitFor's default. */
const QR_POLL_FAILING = { timeout: 9000 }
const SLOW_CASE_MS = 15000

/** Any call no case answers fails like an unreachable route, never the network. */
function stubFetch() {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 404, headers: { 'content-type': 'application/json' } })))
}

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
}

function renderPlain(ui: React.ReactElement) {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client()}>{ui}</QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  resetSeenNotices()
  localStorage.clear()
  sessionStorage.clear()
  stubFetch()
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

// ---------------------------------------------------------------------------
// Settings > Secrets
// ---------------------------------------------------------------------------

describe('SecretsPanel', () => {
  type Managed = { name: string; kind: string }
  function listAnswer(names: string[], managed: Managed[] = []) {
    vi.spyOn(api, 'secretsList').mockResolvedValue({
      names,
      items: names.map(name => ({ name, type: 'secret', revision: 'r-' + name })),
      managed,
    } as never)
    vi.spyOn(api, 'secretsUsage').mockResolvedValue({ usage: {}, incomplete: [] } as never)
  }
  const mount = () => renderPlain(<SecretsPanel />)

  it('SecretsPanel.tsx:515 carries the report of api.secretsSave (ItemForm save): none', async () => {
    listAnswer([])
    vi.spyOn(api, 'secretsSave').mockRejectedValue(gatewayFailure(503, '/api/secrets'))
    const user = userEvent.setup()
    mount()
    await user.click(await screen.findByRole('option', { name: /Add secret/ }))
    await user.type(await screen.findByLabelText('Secret name'), 'MY_KEY')
    await user.type(screen.getByLabelText('Secret value'), 'sk-abc')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/Could not save secret: gateway 503/)).toBeInTheDocument()
    const notice = lastNotice('Could not save secret')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })

  it('SecretsPanel.tsx:726 carries the report of api.secretsSave (ManagedPane set): none', async () => {
    listAnswer([], [{ name: 'WAKATIME_API_KEY', kind: 'wakatime_api_key' }])
    vi.spyOn(api, 'secretsSave').mockRejectedValue(gatewayFailure(502, '/api/secrets'))
    const user = userEvent.setup()
    mount()
    await user.click(await screen.findByRole('option', { name: /WAKATIME_API_KEY/ }))
    await user.type(await screen.findByLabelText(i18nT('settings.secrets.wakatime_api_key_label')), 'waka-1')
    await user.click(screen.getByRole('button', { name: 'Save WAKATIME_API_KEY' }))
    expect(await screen.findByText(/Could not save secret: gateway 502/)).toBeInTheDocument()
    const notice = lastNotice('Could not save secret')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })

  it('SecretsPanel.tsx:729 carries the report of api.secretsDelete (ManagedPane delete): none', async () => {
    listAnswer(['JIRA_API_TOKEN'], [{ name: 'JIRA_API_TOKEN', kind: 'jira_api_token' }])
    vi.spyOn(api, 'secretsDelete').mockRejectedValue(gatewayFailure(500, '/api/secrets/JIRA_API_TOKEN'))
    const user = userEvent.setup()
    mount()
    await user.click(await screen.findByRole('option', { name: /JIRA_API_TOKEN/ }))
    await user.click(await screen.findByRole('button', { name: 'Delete Jira API token' }))
    await user.click(screen.getByRole('button', { name: 'Delete' }))
    expect(await screen.findByText(/Could not delete secret: gateway 500/)).toBeInTheDocument()
    const notice = lastNotice('Could not delete secret')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })

  it('SecretsPanel.tsx:912 carries the report of api.secretsDelete (ItemPane delete): none', async () => {
    listAnswer(['TEST_KEY'])
    vi.spyOn(api, 'secretsDelete').mockRejectedValue(gatewayFailure(409, '/api/secrets/TEST_KEY'))
    const user = userEvent.setup()
    mount()
    await user.click(await screen.findByRole('option', { name: /TEST_KEY/ }))
    await user.click(await screen.findByRole('button', { name: 'Delete secret TEST_KEY' }))
    await user.click(screen.getByRole('button', { name: 'Delete' }))
    expect(await screen.findByText(/Could not delete secret: gateway 409/)).toBeInTheDocument()
    const notice = lastNotice('Could not delete secret')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })

  it('SecretsPanel.tsx:load_error carries the report of api.secretsList (list read): none', async () => {
    vi.spyOn(api, 'secretsList').mockRejectedValue(gatewayFailure(503, '/api/secrets'))
    vi.spyOn(api, 'secretsUsage').mockResolvedValue({ usage: {}, incomplete: [] } as never)
    mount()
    expect(await screen.findByText(/Could not load secrets: gateway 503/)).toBeInTheDocument()
    const notice = lastNotice('Could not load secrets')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })
})

// ---------------------------------------------------------------------------
// Settings > Slack setup wizard
// ---------------------------------------------------------------------------

describe('SlackSetupWizard', () => {
  it('SlackSetupWizard.tsx:166 carries the report of api.saveSlackConfig (saveMut): none', async () => {
    vi.spyOn(api, 'getSlackManifestStatus').mockResolvedValue({
      features: [], required_scopes: [], required_events: [], required_features: [], feature_changes: {},
      install: { status: 'up_to_date', missing_scopes: [], extra_scopes: [], disabled_features: [], app_id: 'A1', team_id: 'T1', reason: '' },
      app_manifest_url: '', app_basic_info_url: '', app_dm_url: '',
    } as SlackManifestStatus)
    vi.spyOn(api, 'saveSlackConfig').mockRejectedValue(gatewayFailure(503, '/api/slack/config'))
    const data = {
      connected: false, connect_error: '', configured: false, read_only: false,
      bot_token_set: true, app_token_set: false, bot_token_preview: '', app_token_preview: '',
      owner_id: '', command: 'kirocrew', allowed_enterprise_ids: [], reactions_enabled: true, show_thinking: false,
    } as SlackConfigData
    renderWithProviders(<SlackSetupWizard data={data} onSaved={vi.fn()} describeConnectError={code => code} />)
    fireEvent.change(screen.getByTestId('slack-wizard-app-token'), { target: { value: 'xapp-placeholder' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify and save/ }))
    expect(await screen.findByText('gateway 503')).toBeInTheDocument()
    const notice = lastNotice('gateway 503')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })
})

// ---------------------------------------------------------------------------
// Settings > Channels: QR sign-in polls
// ---------------------------------------------------------------------------

describe('QR sign-in polls', () => {
  const POLL_FAILING = 'Could not check whether the code was scanned'

  it('WhatsAppPanel.tsx:801 carries the report of api.whatsAppQrStatus (QR poll): none', async () => {
    vi.spyOn(api, 'getWhatsAppConfig').mockResolvedValue({
      configured: true, connected: false, connect_error: '', read_only: false, enabled: true,
      dm_policy: 'self', allowed_wa_ids: [], groups: [], session_folder: '', state: 'pairing',
    } as never)
    vi.spyOn(api, 'getWhatsAppGroups').mockResolvedValue({ groups: [] } as never)
    vi.spyOn(api, 'whatsAppQrStart').mockResolvedValue({ ok: true, state: 'pairing' } as never)
    vi.spyOn(api, 'whatsAppQrStatus').mockRejectedValue(gatewayFailure(502, '/api/channels/whatsapp/qr/status'))
    renderWithProviders(<WhatsAppPanel />)
    const button = await screen.findByRole('button', { name: /Show pairing code/ })
    await waitFor(() => expect(button).toBeEnabled())
    fireEvent.click(button)
    expect(await screen.findByTestId('whatsapp-poll-failing', undefined, QR_POLL_FAILING)).toBeInTheDocument()
    const notice = lastNotice(POLL_FAILING)
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  }, SLOW_CASE_MS)

  it('WeixinPanel.tsx:291 carries the report of api.weixinQrStatus (QR poll): none', async () => {
    vi.spyOn(api, 'getWeixinConfig').mockResolvedValue({
      connected: false, connect_error: '', configured: false, read_only: false, credential_set: false,
      enabled: true, account_id: '', dm_policy: 'open', allowed_user_ids: [],
    } as never)
    vi.spyOn(api, 'weixinQrStart').mockResolvedValue({ session_id: 'sess-1', qrcode_img_content: 'data:image/png;base64,AAAA' } as never)
    vi.spyOn(api, 'weixinQrStatus').mockRejectedValue(gatewayFailure(500, '/api/channels/weixin/qr/status'))
    renderWithProviders(<WeixinPanel />)
    fireEvent.click(await screen.findByTestId('weixin-connect'))
    expect(await screen.findByTestId('weixin-poll-failing', undefined, QR_POLL_FAILING)).toBeInTheDocument()
    const notice = lastNotice(POLL_FAILING)
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  }, SLOW_CASE_MS)
})

// ---------------------------------------------------------------------------
// MCP: custom server form and row sign-in
// ---------------------------------------------------------------------------

describe('MCP', () => {
  const STDIO = { command: 'npx', args: ['-y', '@acme/weather'], env: { KEY: '' } }

  it('McpCustomServerModal.tsx:322 carries the report of api.mcpCustomAdd / mcpCustomUpdate: none', async () => {
    vi.spyOn(api, 'mcpCustomAdd').mockRejectedValue(gatewayFailure(503, '/api/mcp/custom'))
    const user = userEvent.setup()
    const added = renderPlain(<McpCustomServerModal open onClose={vi.fn()} />)
    await user.click(screen.getByLabelText('Servers JSON'))
    await user.paste(JSON.stringify({ mcpServers: { weather: STDIO } }))
    await user.click(screen.getByRole('button', { name: /Add/ }))
    expect(await screen.findByTestId('mcp-custom-submit-error')).toHaveTextContent('gateway 503')
    expect(lastNotice('gateway 503')).toBeDefined()
    expect(lastNotice('gateway 503')?.report).toBeUndefined()
    added.unmount()

    vi.spyOn(api, 'mcpCustomGet').mockResolvedValue({ name: 'weather', spec: STDIO, enabled: false } as never)
    vi.spyOn(api, 'mcpCustomUpdate').mockRejectedValue(gatewayFailure(502, '/api/mcp/custom/weather'))
    renderPlain(<McpCustomServerModal open onClose={vi.fn()} editName="weather" />)
    const textarea = await screen.findByLabelText('Server spec JSON')
    await waitFor(() => expect(textarea).toHaveValue(JSON.stringify(STDIO, null, 2)))
    await user.clear(textarea)
    await user.click(textarea)
    await user.paste(JSON.stringify({ url: 'https://mcp.example.com/sse' }))
    await user.click(screen.getByRole('button', { name: /Save/ }))
    expect(await screen.findByTestId('mcp-custom-submit-error')).toHaveTextContent('gateway 502')
    expect(lastNotice('gateway 502')).toBeDefined()
    expect(lastNotice('gateway 502')?.report).toBeUndefined()
  })

  it('McpRowSignIn.tsx:333 carries the report of api.connectionsMint: none', async () => {
    vi.spyOn(api, 'connectionsMint').mockRejectedValue(gatewayFailure(500, '/api/connections/mint'))
    const state = vi.spyOn(api, 'connectionsMintState')
    renderPlain(<McpRowSignIn target={{ slug: 'notion' }} serverName="notion" />)
    fireEvent.click(screen.getByRole('button', { name: /Sign in/ }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/Could not start the sign-in/)
    expect(state).not.toHaveBeenCalled()
    const notice = lastNotice('Could not start the sign-in')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })
})

// ---------------------------------------------------------------------------
// Decision model: the hosted provider's key
// ---------------------------------------------------------------------------

describe('DecisionsHostedKeyField', () => {
  it('DecisionsHostedKeyField.tsx:155 carries the report of api.secretsList (list read): none', async () => {
    vi.spyOn(api, 'secretsList').mockRejectedValue(gatewayFailure(500, '/api/secrets'))
    renderPlain(<DecisionsHostedKeyField disabled={false} />)
    expect(await screen.findByText(/Could not load secrets: gateway 500/)).toBeInTheDocument()
    const notice = lastNotice('Could not load secrets')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })

  it('DecisionsHostedKeyField.tsx:161 carries the report of api.secretsSave / secretsDelete: none', async () => {
    const failed = i18nT('pages.developer.featurePreviewsTab.decisions_save_failed')
    vi.spyOn(api, 'secretsList').mockResolvedValue({ names: [] } as never)
    vi.spyOn(api, 'secretsSave').mockRejectedValue(gatewayFailure(503, '/api/secrets'))
    const saved = renderPlain(<DecisionsHostedKeyField disabled={false} />)
    const field = await screen.findByTestId('decisions-hosted-key')
    const input = await within(field).findByLabelText(i18nT('pages.developer.featurePreviewsTab.decisions_api_key_label'))
    fireEvent.change(input, { target: { value: 'sk-hosted' } })
    fireEvent.click(within(field).getByRole('button', { name: i18nT('pages.developer.featurePreviewsTab.decisions_api_key_save') }))
    expect(await screen.findByText(failed)).toBeInTheDocument()
    expect(lastNotice(failed)).toBeDefined()
    expect(lastNotice(failed)?.report).toBeUndefined()
    saved.unmount()
    resetSeenNotices()

    vi.spyOn(api, 'secretsList').mockResolvedValue({ names: ['TYPESAFE_API_KEY'] } as never)
    vi.spyOn(api, 'secretsDelete').mockRejectedValue(gatewayFailure(502, '/api/secrets/TYPESAFE_API_KEY'))
    renderPlain(<DecisionsHostedKeyField disabled={false} />)
    const remove = i18nT('pages.developer.featurePreviewsTab.decisions_api_key_remove')
    fireEvent.click(await screen.findByRole('button', { name: remove }))
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.developer.featurePreviewsTab.decisions_api_key_delete') }))
    expect(await screen.findByText(failed)).toBeInTheDocument()
    expect(api.secretsDelete).toHaveBeenCalled()
    expect(lastNotice(failed)).toBeDefined()
    expect(lastNotice(failed)?.report).toBeUndefined()
  })
})

// ---------------------------------------------------------------------------
// Settings > Agent Harness: the vault list read
// ---------------------------------------------------------------------------

describe('agent harness key cards', () => {
  beforeEach(() => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ agent: {} } as never)
  })

  it('DeepSeekKeyCard.tsx:66 carries the report of api.secretsList (list read): none', async () => {
    vi.spyOn(api, 'secretsList').mockRejectedValue(gatewayFailure(503, '/api/secrets'))
    const failed = i18nT('pages.developer.deepseekKey.read_failed')
    renderPlain(<DeepSeekKeyCard />)
    expect(await screen.findByText(failed)).toBeInTheDocument()
    expect(lastNotice(failed)).toBeDefined()
    expect(lastNotice(failed)?.report).toBeUndefined()
  })

  it('StrandsSetupCard.tsx:240 carries the report of api.secretsList (list read): none', async () => {
    vi.spyOn(api, 'secretsList').mockRejectedValue(gatewayFailure(502, '/api/secrets'))
    const failed = i18nT('pages.developer.strandsSetup.read_failed')
    renderPlain(<StrandsSetupCard />)
    expect(await screen.findByText(failed)).toBeInTheDocument()
    expect(lastNotice(failed)).toBeDefined()
    expect(lastNotice(failed)?.report).toBeUndefined()
  })
})

// ---------------------------------------------------------------------------
// Settings > Remote Crews: calls that answer a LaunchJob
// ---------------------------------------------------------------------------

describe('RemoteCrewPanel', () => {
  const AWS_EC2_ROW = {
    id: 'aws_ec2', kind: 'aws_ec2', label: 'AWS EC2 in your own account', posix_only: true,
    steps: [
      { key: 'preflight', label: 'Check your AWS setup' },
      { key: 'provision', label: 'Create the instance' },
      { key: 'signin', label: 'Sign in to Kiro' },
      { key: 'connect', label: 'Connect' },
    ],
  }
  const base = {
    id: 'j-1', tag: 'kc-5e10bb', instance_id: 'i-0abc123456789def0', profile: '', region: 'us-east-1',
    provider_id: 'aws_ec2', size_key: 'balanced', signin_detected: false, created_at: 0, updated_at: 0,
  }
  const SIGNING_IN = {
    ...base,
    status: 'awaiting_signin' as const,
    signin: { url: 'https://view.awsapps.com/start/#/device?user_code=AB-12', code: 'AB-12' },
    steps: [
      { key: 'preflight', label: 'Check your AWS setup', state: 'done' as const },
      { key: 'provision', label: 'Create the instance', state: 'done' as const },
      { key: 'signin', label: 'Sign in to Kiro', state: 'active' as const },
      { key: 'connect', label: 'Connect', state: 'pending' as const },
    ],
  }
  const UNSIGNED = {
    ...base,
    status: 'done' as const,
    signin: null,
    steps: [
      { key: 'preflight', label: 'Check your AWS setup', state: 'done' as const },
      { key: 'provision', label: 'Create the instance', state: 'done' as const },
      { key: 'signin', label: 'Sign in to Kiro', state: 'skipped' as const, detail: 'Not signed in yet — finish it in the sign-in box below.' },
      { key: 'connect', label: 'Connect', state: 'done' as const, detail: 'Added to My Crews. Sign in to Kiro on the crew after you connect.' },
    ],
  }

  /** A crew already registered whose sign-in still runs: its Stop keeps the crew. */
  const REGISTERED_SIGNING_IN = {
    ...UNSIGNED,
    status: 'awaiting_signin' as const,
    signin: { url: 'https://view.awsapps.com/start/#/device?user_code=LIVE', code: 'LIVE' },
  }

  function useJob(job: unknown) {
    vi.spyOn(api, 'cloudLaunches').mockResolvedValue({ jobs: [job] } as never)
    vi.spyOn(api, 'cloudLaunchStatus').mockResolvedValue(job as never)
  }

  beforeEach(() => {
    vi.spyOn(api, 'cloudProvisioners').mockResolvedValue({ provisioners: [AWS_EC2_ROW] } as never)
    vi.spyOn(api, 'cloudPreflight').mockResolvedValue({
      reachable: true, account: '1234•••7890', arn: 'arn:aws:iam::x:user/dev',
      ec2_reachable: true, cloudformation_reachable: true, ssm_reachable: true,
      session_manager_plugin: true, note: '', detail: '',
    } as never)
    vi.spyOn(api, 'cloudIdentity').mockResolvedValue({ identity: null, suggested_target: null, discovery: 'read' } as never)
    vi.spyOn(api, 'listInstances').mockResolvedValue({ active: true, warm_set_cap: 5, instances: [] } as never)
    vi.spyOn(api, 'cloudLaunchSignin').mockRejectedValue(
      new ApiError(409, 'no sign-in pending', JSON.stringify({ code: 'no_signin_pending' })),
    )
  })

  async function openSetup(u: ReturnType<typeof userEvent.setup>) {
    renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
    await u.click(await screen.findByRole('button', { name: 'Add Crew' }))
    await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
    return screen.findByRole('dialog')
  }

  it('RemoteCrewPanel.tsx:868 carries the report of api.cloudLaunchCancel (cancelMutation): none', async () => {
    useJob(REGISTERED_SIGNING_IN)
    vi.spyOn(api, 'cloudLaunchCancel').mockRejectedValue(gatewayFailure(503, '/api/cloud/launch/j-1/cancel'))
    const u = userEvent.setup()
    await openSetup(u)
    await u.click(await screen.findByRole('button', { name: /keep the crew/i }))
    await waitFor(() => expect(api.cloudLaunchCancel).toHaveBeenCalledWith('j-1'))
    expect((await screen.findAllByText('gateway 503')).length).toBeGreaterThan(0)
    const notice = lastNotice('gateway 503')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })

  it('RemoteCrewPanel.tsx:957 carries the report of api.cloudLaunchSigninRestart (signinRestartMutation): none', async () => {
    useJob(UNSIGNED)
    vi.spyOn(api, 'cloudLaunchSigninRestart').mockRejectedValue(gatewayFailure(502, '/api/cloud/launch/j-1/signin/restart'))
    const u = userEvent.setup()
    await openSetup(u)
    await u.click(await screen.findByRole('button', { name: /Start sign-in/i }))
    await waitFor(() => expect(api.cloudLaunchSigninRestart).toHaveBeenCalledWith('j-1'))
    expect((await screen.findAllByText('gateway 502')).length).toBeGreaterThan(0)
    const notice = lastNotice('gateway 502')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })

  it('RemoteCrewPanel.tsx:967 carries the report of api.cloudLaunchSigninSkip (signinSkipMutation): none', async () => {
    useJob(SIGNING_IN)
    vi.spyOn(api, 'cloudLaunchSigninSkip').mockRejectedValue(gatewayFailure(500, '/api/cloud/launch/j-1/signin/skip'))
    const u = userEvent.setup()
    const dialog = await openSetup(u)
    await u.click(await within(dialog).findByTestId('signin-skip'))
    await waitFor(() => expect(api.cloudLaunchSigninSkip).toHaveBeenCalledWith('j-1'))
    expect((await screen.findAllByText('gateway 500')).length).toBeGreaterThan(0)
    const notice = lastNotice('gateway 500')
    expect(notice).toBeDefined()
    expect(notice?.report).toBeUndefined()
  })
})

