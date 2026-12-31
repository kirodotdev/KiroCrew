/**
 * The Session Manager plugin row when the plugin is installed but refused by the
 * gateway's safety check: the reason is said in the reader's language from the
 * kind of refusal the gateway names, the diagnosis is the alert, and the steps
 * and the ownership command's note sit under it as plain text. A plugin that
 * is simply not installed gets a plain next step instead: admin rights for a
 * sudo install, AWS's install page when the gateway has no command. The
 * checklist's pending rows, drawn while a check with no earlier answer runs,
 * share this harness.
 */
import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from './helpers'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import {
  REMOTE_CREW_PREFLIGHT_GUIDE_URL,
  SESSION_MANAGER_PLUGIN_INSTALL_URL,
  awsCliRefusalCopy,
  awsCliRefusalReport,
  credentialHelperMissingSentence,
  envCredentialsSentence,
  pluginLeftOffSentence,
  pluginMissingSteps,
  pluginRefusalCopy,
  pluginRefusalReport,
} from '../pages/settings/remoteCrewPluginRefusal'
import { __resetErrorJournalForTests } from '../utils/errorReport'
import { copyToClipboard } from '../utils/clipboard'
import type { CloudPreflight } from '../api/client'

vi.mock('../utils/clipboard', () => ({ copyToClipboard: vi.fn(async () => true) }))

vi.mock('../api/client', () => {
  class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.status = status
      this.body = body
    }
  }
  return {
    ApiError,
    isAuthExpiredError: () => false,
    api: {
      listInstances: vi.fn(),
      addInstance: vi.fn(),
      connectInstance: vi.fn(),
      disconnectInstance: vi.fn(),
      removeInstance: vi.fn(),
      instanceStatus: vi.fn(),
      updateInstance: vi.fn(),
      patchConfig: vi.fn(),
      cloudLaunches: vi.fn(),
      cloudPreflight: vi.fn(),
      cloudProvisioners: vi.fn(),
      cloudIamPolicy: vi.fn(),
      cloudLaunch: vi.fn(),
      cloudIdentity: vi.fn(),
      cloudLaunchStatus: vi.fn(),
      cloudLaunchCancel: vi.fn(),
      cloudLaunchSignin: vi.fn(),
      cloudStop: vi.fn(),
      cloudStart: vi.fn(),
      cloudDestroy: vi.fn(),
    },
  }
})
import { api, ApiError } from '../api/client'

const PLUGIN = '/usr/local/sessionmanagerplugin/bin/session-manager-plugin'
const CHOWN = 'sudo chown -R root:wheel /usr/local/sessionmanagerplugin'
const PREFLIGHT_OK: CloudPreflight = {
  reachable: true, account: '1234•••7890', arn: 'arn:aws:iam::x:user/dev',
  ec2_reachable: true, cloudformation_reachable: true, ssm_reachable: true,
  session_manager_plugin: true, note: '', detail: '',
}
const AWS_EC2_ROW = {
  id: 'aws_ec2',
  kind: 'aws_ec2',
  label: 'AWS EC2 in your own account',
  posix_only: true,
  steps: [
    { key: 'preflight', label: 'Check your AWS setup' },
    { key: 'provision', label: 'Create the instance' },
    { key: 'signin', label: 'Sign in to Kiro' },
    { key: 'connect', label: 'Connect' },
  ],
}

/** A row title in the answered checklist: the pending rows carry the same titles. */
const ANSWERED = 'ul:not([aria-busy]) div'

/** A preflight whose plugin was found at PLUGIN and refused. */
function refused(over: Partial<CloudPreflight>): CloudPreflight {
  return {
    ...PREFLIGHT_OK,
    session_manager_plugin: false,
    session_manager_plugin_command: '',
    session_manager_plugin_refused_path: PLUGIN,
    session_manager_plugin_refused_reason: '',
    session_manager_plugin_refused_code: '',
    session_manager_plugin_refused_owner: '',
    session_manager_plugin_refused_owner_uid: null,
    ...over,
  }
}

async function openSetup(preflight: CloudPreflight) {
  vi.mocked(api.cloudPreflight).mockResolvedValue(preflight)
  const u = userEvent.setup()
  renderWithProviders(<RemoteCrewPanel />)
  await u.click(await screen.findByRole('button', { name: 'Add Crew' })); await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
  const notice = (await screen.findByText(/^Found at \/usr\/local\/sessionmanagerplugin/)).closest('[role="alert"]') as HTMLElement
  expect(notice).not.toBeNull()
  return { notice, row: notice.closest('li') as HTMLElement }
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  __resetErrorJournalForTests()
  vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [] })
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [] })
  vi.mocked(api.cloudProvisioners).mockResolvedValue({ provisioners: [AWS_EC2_ROW] })
  vi.mocked(api.cloudIdentity).mockResolvedValue({ identity: { account_type: 'BuilderId' }, suggested_target: { license: '', start_url: '', region: '' } })
})

describe('RemoteCrewPanel checklist while a check with no earlier answer runs', () => {
  it('lists every check the answer fills in, each still checking', async () => {
    let answer!: (p: CloudPreflight) => void
    vi.mocked(api.cloudPreflight).mockReturnValue(new Promise<CloudPreflight>(r => { answer = r }))
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await u.click(await screen.findByRole('button', { name: 'Add Crew' })); await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
    const titles = (list: HTMLElement) => within(list).getAllByRole('listitem').map(r => r.querySelector('.font-medium')?.textContent)

    const pending = await screen.findByRole('list', { busy: true })
    for (const r of within(pending).getAllByRole('listitem')) {
      expect(within(r).getByText('Checking…')).toBeInTheDocument()
      expect(r.querySelector('.lucide-refresh-cw')).not.toBeNull()
      expect(r.querySelector('.lucide-x, .lucide-check')).toBeNull()
    }
    expect(within(pending).queryByRole('button')).toBeNull()
    const pendingTitles = titles(pending)
    expect(pendingTitles.length).toBeGreaterThan(0)

    // The answer fills in the same rows, in the same order.
    answer(PREFLIGHT_OK)
    const answered = (await screen.findByText(pendingTitles[0] as string, { selector: ANSWERED })).closest('ul') as HTMLElement
    expect(titles(answered)).toEqual(pendingTitles)
  })
})

describe('RemoteCrewPanel refused plugin row', () => {
  it('says the refusal in its own words, and sets the steps and the command note outside the alert', async () => {
    const reason = 'executable parent is owned by another user (uid 1501)'
    const { notice, row } = await openSetup(refused({
      session_manager_plugin_command: CHOWN,
      session_manager_plugin_refused_reason: reason,
      session_manager_plugin_refused_code: 'other_owner',
      session_manager_plugin_refused_owner_uid: 1501,
    }))

    // The diagnosis: translated from the code, not the check's English words.
    expect(notice).toHaveTextContent(/it, or a folder above it, belongs to another user account \(user ID 1501, which has no name on the computer that runs .+\)\. .+ runs only programs owned by its own account or by the system administrator account \(root\)\./)
    // The check's own words are the notice's smaller monospace second line,
    // and the hand-off carries them (see the report test below).
    const raw = within(notice).getByText(reason)
    expect(raw.className).toMatch(/\bfont-mono\b/)
    expect(within(notice).getByRole('button', { name: /Ask the agent/i })).toBeInTheDocument()
    // The reinstall caution and the steps are plain text, not inside the alert.
    const steps = within(row).getByText(/reinstall it from AWS first\. Then run the command below to make its install folder root-owned/)
    expect(notice.contains(steps)).toBe(false)
    expect(notice).not.toHaveTextContent(/reinstall/)
    const install = within(row).getByRole('link', { name: /Open AWS’s Session Manager plugin install page/ })
    expect(notice.contains(install)).toBe(false)
    expect(install).toHaveAttribute(
      'href',
      'https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html',
    )
    // The caution comes before the command; the note on where it runs follows it.
    const command = within(row).getByText(CHOWN)
    const note = within(row).getByText(/Run it in a terminal on the computer that runs .+, from an administrator account: sudo asks for that account’s password\. It changes only who owns the plugin’s install folder and the files in it\./)
    expect(steps.compareDocumentPosition(command) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(command.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(notice.contains(note)).toBe(false)
    expect(screen.queryByText(/Not installed/)).not.toBeInTheDocument()
    // The row's error circle is the only failure mark.
    expect(row.querySelectorAll('.lucide-x')).toHaveLength(1)
  })

  it('names the owning account when the gateway knows its name', async () => {
    const { notice } = await openSetup(refused({
      session_manager_plugin_command: CHOWN,
      session_manager_plugin_refused_reason: 'executable is owned by another user (uid 502)',
      session_manager_plugin_refused_code: 'other_owner',
      session_manager_plugin_refused_owner: 'alex',
      session_manager_plugin_refused_owner_uid: 502,
    }))
    expect(notice).toHaveTextContent(/it, or a folder above it, belongs to another user account \(alex, user ID 502\)\./)
  })

  it('falls back to the check’s English reason for a kind it has no words for', async () => {
    const reason = 'executable hierarchy is not accessible'
    const { notice, row } = await openSetup(refused({ session_manager_plugin_refused_reason: reason }))
    expect(notice).toHaveTextContent(`will not run it: ${reason}.`)
    // Shown once: no separate detail line repeats it.
    expect(within(row).getAllByText(new RegExp(reason))).toHaveLength(1)
    // No known command: the next step is plain text, with no command or note,
    // and it points at the hand-off for a reader who does not know how.
    const next = within(row).getByText('Fix the file’s ownership or permissions, then re-check. If you are not sure how, use “Ask the agent”.')
    expect(notice.contains(next)).toBe(false)
    expect(within(row).queryByRole('button', { name: /Copy command/i })).toBeNull()
    expect(within(row).queryByText(/Run it in a terminal/)).toBeNull()
    expect(within(row).queryByRole('link', { name: /install page/ })).toBeNull()
    // With no command to offer, the row points at the guide's troubleshooting entry.
    const guide = within(row).getByRole('link', { name: 'Open the troubleshooting steps in the Remote Crew on EC2 guide' })
    expect(notice.contains(guide)).toBe(false)
    expect(guide).toHaveAttribute('href', REMOTE_CREW_PREFLIGHT_GUIDE_URL)
    expect(REMOTE_CREW_PREFLIGHT_GUIDE_URL).toMatch(/docs\/guides\/remote-crew-on-ec2\.md#set-up-pre-flight-credential-helper-not-found-or-plugin-refused$/)
  })

  it('names every refused file and folder under the sentence, one per line, and hands them to the agent', async () => {
    const owned = 'executable parent is owned by another user (uid 1501)'
    const p = refused({
      session_manager_plugin_command: CHOWN,
      session_manager_plugin_refused_reason: owned,
      session_manager_plugin_refused_code: 'other_owner',
      session_manager_plugin_refused_owner_uid: 1501,
      session_manager_plugin_refused_components: [
        { path: '/usr/local/bin', reason: owned },
        { path: '/usr/local/sessionmanagerplugin', reason: owned },
      ],
    })
    const { notice } = await openSetup(p)
    const lines = `/usr/local/bin: ${owned}\n/usr/local/sessionmanagerplugin: ${owned}`
    const raw = within(notice).getByText(lines.replaceAll('\n', ' '))
    expect(raw.textContent).toBe(lines)
    expect(raw.className).toMatch(/\bfont-mono\b/)
    expect(raw.className).toMatch(/\bwhitespace-pre-wrap\b/)
    expect(pluginRefusalReport(p, pluginRefusalCopy(p)!).detail).toBe(lines)
  })

  it('offers no guide link when it shows the ownership command', async () => {
    const { row } = await openSetup(refused({
      session_manager_plugin_command: CHOWN,
      session_manager_plugin_refused_reason: 'executable is owned by another user (uid 502)',
      session_manager_plugin_refused_code: 'other_owner',
      session_manager_plugin_refused_owner_uid: 502,
    }))
    expect(within(row).queryByRole('link', { name: /Remote Crew on EC2 guide/ })).toBeNull()
  })
})

describe('RemoteCrewPanel sandbox refusal copy', () => {
  /** Open the setup tab with the AWS check refused by the sandbox, as the gateway's 503 says. */
  async function openRefused(kind: string, remedy: string, fixCommand: string | null = null) {
    vi.mocked(api.cloudPreflight).mockRejectedValue(new ApiError(503, 'x', JSON.stringify({
      code: 'sandbox_unavailable', kind, detail: 'probe', remedy, fix_command: fixCommand,
    })))
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await u.click(await screen.findByRole('button', { name: 'Add Crew' }))
    await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
  }

  it.each(['transient', 'no_backend'])('names a cap read as 0 on a %s refusal', async (kind) => {
    // The probe read user.max_user_namespaces as 0, so no moment clears it and the
    // host does have a sandbox once the cap is raised: neither older sentence fits.
    await openRefused(kind, 'userns_cap_zero')

    const message = await screen.findByText(/user namespaces are disabled on this host/)
    expect(message).toHaveTextContent(/kirocrew doctor/)
    expect(screen.queryByText(/temporary limit/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Re-check in a moment/)).not.toBeInTheDocument()
    expect(screen.queryByText(/has no sandbox for the aws command/)).not.toBeInTheDocument()
  })

  it('keeps the busy copy for the ambiguous cap token', async () => {
    await openRefused('transient', 'max_user_namespaces')

    expect(await screen.findByText(/temporary limit/)).toBeInTheDocument()
    expect(screen.queryByText(/user namespaces are disabled on this host/)).not.toBeInTheDocument()
  })

  it('offers the fix the gateway names for an AppArmor denial as a command to copy', async () => {
    const command = "/opt/kc/bin/kirocrew sandbox install-profile --path '/opt/Kiro Crew.AppImage'"
    await openRefused('no_backend', 'apparmor_userns', command)

    const alert = (await screen.findByText(/an AppArmor setting on this computer stops the sandbox/)).closest('[role="alert"]') as HTMLElement
    expect(alert).toHaveTextContent(/asks for your sudo password/)
    expect(alert).not.toHaveTextContent(/kirocrew doctor/)
    expect(within(alert).getByText(command, { selector: 'code' })).toBeInTheDocument()
    await userEvent.setup().click(within(alert).getByRole('button', { name: 'Copy command' }))
    expect(copyToClipboard).toHaveBeenCalledWith(command)
  })

  it('gives the steps for the Docker host when the gateway runs in a container', async () => {
    await openRefused('no_backend', 'container_apparmor_userns')

    const alert = (await screen.findByText(/the Docker host blocks the sandbox/)).closest('[role="alert"]') as HTMLElement
    expect(within(alert).getByText(/apparmor_parser -r/, { selector: 'code' })).toBeInTheDocument()
    expect(within(alert).getByText(/--security-opt apparmor=kirocrew-docker/, { selector: 'code' })).toBeInTheDocument()
    expect(alert).not.toHaveTextContent(/has no sandbox/)
  })
})

describe('credentialHelperMissingSentence', () => {
  it('leads with the edit, names the config file and the setting, and says how to find the path', () => {
    const s = credentialHelperMissingSentence('sso-cred-helper')
    // `which` only finds the helper on the gateway's computer, as the gateway's
    // own account, so the sentence says where to run it.
    expect(s).toMatch(new RegExp(
      '^Give sso-cred-helper its full path in the credential_process line of your AWS config file \\(usually ~/\\.aws/config\\), then re-check\\. '
      + 'The AWS CLI could not find it on the gateway’s PATH\\. To get the full path, run which sso-cred-helper in a terminal '
      + 'on the computer that runs \\S.*, from the account that runs it\\.$',
    ))
    expect(s).not.toMatch(/It is usually the program/)
  })
})

describe('pluginRefusalCopy', () => {
  const base = { session_manager_plugin_refused_reason: 'the check’s words' }

  it.each([
    ['world_writable', /will not run it: any account can change the file or a folder above it\.$/],
    ['root_gateway', /will not run it: .+ is running as root, and it runs no helper program as root\.$/],
    ['strict_policy', /will not run it: the strict check \(KIROCREW_PROVIDER_BIN_STRICT\) is on, and it accepts only a file and folders that only root can change, at a path with no symbolic links\.$/],
  ])('says the %s refusal in its own sentence', (code, sentence) => {
    const copy = pluginRefusalCopy(refused({ ...base, session_manager_plugin_refused_code: code }))
    expect(copy?.failure).toMatch(sentence)
    expect(copy?.failure).toMatch(/^Found at \/usr\/local\/sessionmanagerplugin\/bin\/session-manager-plugin, /)
    expect(copy?.failureDetail).toBe('the check’s words')
  })

  it.each([
    ['root_gateway', /^Start .+ from a regular account instead of root, then re-check\.$/],
    ['strict_policy', /^A program in \/usr\/local\/bin is used only if its path there goes through no symbolic link, and only root can change it and every folder above it\. An administrator has to set that up; then re-check\.$/],
    ['world_writable', /^Uninstall it, .+ then install it again with AWS’s own installer and re-check\. Do not make it pass by changing its permissions: it may have been changed\.$/],
    ['other_owner', /^Install a copy with AWS’s own installer, then re-check\. .+ runs that copy only if it and every folder above it belong to root or to the account that runs .+\. If a folder such as \/usr\/local\/bin belongs to the other account, an administrator must make root its owner first\. The guide shows how\.$/],
    ['', /^Fix the file’s ownership or permissions, then re-check\./],
  ])('gives the %s refusal a next step that can clear it', (code, step) => {
    const copy = pluginRefusalCopy(refused({ ...base, session_manager_plugin_refused_code: code, session_manager_plugin_refused_owner_uid: 7 }))
    expect(copy?.steps.text).toMatch(step)
  })

  it('uses the English reason for an owner it can neither name nor number', () => {
    const copy = pluginRefusalCopy(refused({ ...base, session_manager_plugin_refused_code: 'other_owner' }))
    expect(copy?.failure).toMatch(/will not run it: the check’s words\.$/)
    expect(copy?.failureDetail).toBeUndefined()
  })

  it('hands the agent the code and the check’s words with the sentence', () => {
    const p = refused({ ...base, session_manager_plugin_refused_code: 'world_writable' })
    const copy = pluginRefusalCopy(p)!
    const report = pluginRefusalReport(p, copy)
    expect(report).toMatchObject({
      source: 'system',
      code: 'world_writable',
      message: copy.failure,
      detail: 'the check’s words',
      endpoint: '/api/cloud/preflight',
    })
  })

  it('has nothing to say for an accepted or a missing plugin', () => {
    expect(pluginRefusalCopy(PREFLIGHT_OK)).toBeNull()
    expect(pluginRefusalCopy(refused({ session_manager_plugin_refused_path: '' }))).toBeNull()
  })

  it('adds the command note only when there is a command', () => {
    expect(pluginRefusalCopy(refused(base))?.commandNote).toBeUndefined()
    expect(pluginRefusalCopy(refused({ ...base, session_manager_plugin_command: CHOWN }))?.commandNote).toMatch(/^Run it in a terminal/)
  })
})

describe('RemoteCrewPanel refused AWS CLI', () => {
  const CLI = '/opt/homebrew/bin/aws'
  const cliRefused = (over: Partial<CloudPreflight> = {}): CloudPreflight => ({
    ...PREFLIGHT_OK,
    reachable: false,
    account: '',
    detail: 'aws CLI not found — install it first (https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)',
    credential_helper_missing: 'aws',
    aws_cli_refused_path: CLI,
    aws_cli_refused_reason: 'executable is owned by another user (uid 502)',
    aws_cli_refused_code: 'other_owner',
    aws_cli_refused_owner: 'workbrew',
    aws_cli_refused_owner_uid: 502,
    ...over,
  })

  it('says where the CLI was found and why, not that it is missing', async () => {
    vi.mocked(api.cloudPreflight).mockResolvedValue(cliRefused())
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await u.click(await screen.findByRole('button', { name: 'Add Crew' })); await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
    const notice = (await screen.findByText(/^Your AWS credentials were not checked\. Found at \/opt\/homebrew\/bin\/aws, /)).closest('[role="alert"]') as HTMLElement
    expect(notice).toHaveTextContent(/belongs to another user account \(workbrew, user ID 502\)/)
    expect(within(notice).getByText('executable is owned by another user (uid 502)')).toBeInTheDocument()
    const row = notice.closest('li') as HTMLElement
    // No install link, no helper advice and no command: none clears this refusal.
    expect(row).not.toHaveTextContent(/not found|install it first|credential_process/)
    expect(within(row).queryByRole('button', { name: /Copy command/i })).toBeNull()
    // Not the ownership step: making another account's file trusted is the risk.
    const next = within(row).getByText(/^Install a copy with AWS’s own installer, then re-check\./)
    expect(row).not.toHaveTextContent(/Fix the file’s ownership or permissions/)
    expect(next).toHaveTextContent(/If a folder such as \/usr\/local\/bin belongs to the other account/)
    expect(notice.contains(next)).toBe(false)
    expect(within(row).getByRole('link', { name: 'Open the troubleshooting steps in the Remote Crew on EC2 guide' }))
      .toHaveAttribute('href', REMOTE_CREW_PREFLIGHT_GUIDE_URL)
  })

  it('gives a root gateway the step that clears it', () => {
    const copy = awsCliRefusalCopy(cliRefused({ aws_cli_refused_code: 'root_gateway' }))
    expect(copy?.failure).toMatch(/is running as root, and it runs no helper program as root\.$/)
    expect(copy?.steps.text).toMatch(/^Start .+ from a regular account instead of root, then re-check\.$/)
    expect(copy?.commandNote).toBeUndefined()
  })

  it('gives a world-writable CLI the uninstall step, never a permission fix', () => {
    const copy = awsCliRefusalCopy(cliRefused({ aws_cli_refused_code: 'world_writable' }))
    expect(copy?.steps.text).toMatch(/^Uninstall it, .+ Do not make it pass by changing its permissions: it may have been changed\.$/)
    expect(copy?.steps.text).not.toMatch(/Fix the file’s ownership or permissions/)
  })

  it('hands the agent its own report id, code and the check’s words', () => {
    const p = cliRefused()
    const copy = awsCliRefusalCopy(p)!
    expect(awsCliRefusalReport(p, copy)).toMatchObject({
      id: 'remote-crew-aws-cli-refused',
      code: 'other_owner',
      message: copy.failure,
      detail: 'executable is owned by another user (uid 502)',
    })
  })

  it('lists every refused file and folder of the CLI as the check’s words', () => {
    const owned = 'executable parent is owned by another user (uid 502)'
    const p = cliRefused({
      aws_cli_refused_components: [
        { path: CLI, reason: 'executable is owned by another user (uid 502)' },
        { path: '/opt/homebrew', reason: owned },
      ],
    })
    const copy = awsCliRefusalCopy(p)!
    const lines = `${CLI}: executable is owned by another user (uid 502)\n/opt/homebrew: ${owned}`
    expect(copy.failureDetail).toBe(lines)
    expect(awsCliRefusalReport(p, copy).detail).toBe(lines)
  })

  it('has nothing to say once credentials resolve or when no CLI was refused', () => {
    expect(awsCliRefusalCopy(cliRefused({ reachable: true, account: '1234' }))).toBeNull()
    expect(awsCliRefusalCopy(cliRefused({ aws_cli_refused_path: '' }))).toBeNull()
  })
})

describe('RemoteCrewPanel env-var AWS credentials', () => {
  const PARTIAL = 'aws: [ERROR]: Partial credentials found in env, missing: AWS_SECRET_ACCESS_KEY'
  const failed = (over: Partial<CloudPreflight>): CloudPreflight => ({
    ...PREFLIGHT_OK, reachable: false, account: '', detail: PARTIAL, ...over,
  })

  async function credentialsRow(preflight: CloudPreflight) {
    vi.mocked(api.cloudPreflight).mockResolvedValue(preflight)
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await u.click(await screen.findByRole('button', { name: 'Add Crew' })); await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
    return (await screen.findByText('AWS credentials', { selector: ANSWERED })).closest('li') as HTMLElement
  }

  it('leads with the profile to create and folds the CLI’s own error behind Details', async () => {
    const row = await credentialsRow(failed({ env_credentials: true }))
    const lead = within(row).getByText(envCredentialsSentence())
    expect(lead).toHaveTextContent(/^Create an AWS profile: run aws configure sso or aws configure in a terminal/)
    expect(lead).not.toHaveTextContent(/Partial credentials/)
    const notice = lead.closest('[role="alert"]') as HTMLElement
    expect(notice).not.toBeNull()
    expect(within(row).queryByText(PARTIAL)).toBeNull()
    await userEvent.setup().click(within(row).getByRole('button', { name: 'Details' }))
    // Under the sentence, outside the alert: the step leads and the raw text reads as a detail.
    expect(notice.contains(within(row).getByText(PARTIAL))).toBe(false)
  })

  it('still shows the CLI’s error as the failure when the credentials are not env vars', async () => {
    const row = await credentialsRow(failed({ env_credentials: false, detail: 'aws: [ERROR]: Unable to locate credentials' }))
    expect(within(row).getByText(/^aws: \[ERROR\]: Unable to locate credentials/)).toBeInTheDocument()
    expect(row).not.toHaveTextContent(/Create an AWS profile/)
  })
})

describe('RemoteCrewPanel plugin row when the plugin is not installed', () => {
  const DPKG = 'p=$(mktemp) && curl -fsSL https://example.invalid/smp.deb -o "$p" && sudo dpkg -i "$p"'
  const BREW = 'brew install --cask session-manager-plugin'

  /** A preflight whose plugin is simply missing, with *command* as the remedy. */
  function missing(command: string): CloudPreflight {
    return { ...PREFLIGHT_OK, session_manager_plugin: false, session_manager_plugin_command: command }
  }

  async function pluginRow(preflight: CloudPreflight) {
    vi.mocked(api.cloudPreflight).mockResolvedValue(preflight)
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await u.click(await screen.findByRole('button', { name: 'Add Crew' })); await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
    return (await screen.findByText('Session Manager plugin', { selector: ANSWERED })).closest('li') as HTMLElement
  }

  it('picks the step from the command: admin rights for sudo, AWS’s page for none, nothing for brew', () => {
    const link = { href: SESSION_MANAGER_PLUGIN_INSTALL_URL, label: 'Open AWS’s Session Manager plugin install page' }
    expect(pluginMissingSteps(missing(DPKG))).toEqual({
      text: 'Installing it needs admin rights (sudo) on the computer that runs Kiro Crew. If you don’t have them, ask an administrator to install AWS’s Session Manager plugin there, then re-check.',
      link,
    })
    expect(pluginMissingSteps(missing(''))).toEqual({
      text: 'Install it on the computer that runs Kiro Crew by following AWS’s steps, then re-check.',
      link,
    })
    expect(pluginMissingSteps(missing(BREW))).toBeNull()
    // "sudo" only as part of another word is not a sudo step.
    expect(pluginMissingSteps(missing('pseudoinstall smp'))).toBeNull()
    // Installed, or installed and refused (pluginRefusalCopy owns that row): no step.
    expect(pluginMissingSteps(PREFLIGHT_OK)).toBeNull()
    expect(pluginMissingSteps(refused({ session_manager_plugin_command: CHOWN }))).toBeNull()
  })

  it('says a sudo install needs admin rights and links AWS’s page before the command', async () => {
    const row = await pluginRow(missing(DPKG))
    const step = within(row).getByText(/^Installing it needs admin rights \(sudo\)/)
    const link = within(row).getByRole('link', { name: /Open AWS’s Session Manager plugin install page/ })
    expect(link).toHaveAttribute('href', SESSION_MANAGER_PLUGIN_INSTALL_URL)
    const command = within(row).getByText(DPKG)
    // Read before it is run: the step and the link sit above the command.
    expect(step.compareDocumentPosition(command) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(link.compareDocumentPosition(command) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // The not-installed status is still the row's detail, not an alert.
    expect(within(row).getByText(/^Not installed — needed to reach the crew/)).toBeInTheDocument()
    expect(within(row).queryByRole('alert')).not.toBeInTheDocument()
  })

  it('points at AWS’s page when the gateway has no install command', async () => {
    const row = await pluginRow(missing(''))
    expect(within(row).getByText(/^Install it on the computer that runs .* by following AWS’s steps/)).toBeInTheDocument()
    expect(within(row).getByRole('link', { name: /Open AWS’s Session Manager plugin install page/ })).toHaveAttribute('href', SESSION_MANAGER_PLUGIN_INSTALL_URL)
    expect(within(row).queryByRole('button', { name: /Copy command/i })).not.toBeInTheDocument()
  })

  it('adds no step to a Homebrew command, which needs no sudo', async () => {
    const row = await pluginRow(missing(BREW))
    expect(within(row).getByText(BREW)).toBeInTheDocument()
    expect(row).not.toHaveTextContent(/admin rights/)
    expect(within(row).queryByRole('link')).not.toBeInTheDocument()
  })
})

describe('RemoteCrewPanel plugin row when the plugin is installed but its folder is left off', () => {
  const LINK = '/usr/local/bin/session-manager-plugin'
  const FOLDER = '/usr/local/bin'
  const REASON = 'directory is writable by every account'
  const LEFT_OFF: CloudPreflight = {
    ...PREFLIGHT_OK,
    session_manager_plugin_left_off_path: LINK,
    session_manager_plugin_left_off_folder: FOLDER,
    session_manager_plugin_left_off_reason: REASON,
  }

  it('says where it is, which folder is left off and why, and nothing otherwise', () => {
    expect(typeof pluginLeftOffSentence).toBe('function')
    expect(pluginLeftOffSentence(LEFT_OFF)).toBe(
      `Ask the administrator of the computer that runs Kiro Crew to stop other accounts from changing ${FOLDER} and its programs. Until then, Session Manager connections fail: Kiro Crew keeps the aws and ssh programs it starts from finding ${LINK}. Folder check: ${REASON}.`,
    )
    expect(pluginLeftOffSentence(PREFLIGHT_OK)).toBeNull()
    // A plugin that is missing or refused has its own wording.
    expect(pluginLeftOffSentence({ ...LEFT_OFF, session_manager_plugin: false })).toBeNull()
  })

  it('names the strict check’s rules, not other accounts, when that check is on', () => {
    expect(pluginLeftOffSentence({ ...LEFT_OFF, session_manager_plugin_left_off_code: 'strict_policy' })).toBe(
      `Ask the administrator of the computer that runs Kiro Crew to make ${FOLDER}, every folder above it and the aws and session-manager-plugin in it changeable only by root, with no symbolic links. Folder check: ${REASON}.`,
    )
  })

  it('shows the sentence on the row and still counts the plugin as installed', async () => {
    vi.mocked(api.cloudPreflight).mockResolvedValue(LEFT_OFF)
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await u.click(await screen.findByRole('button', { name: 'Add Crew' })); await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
    const row = (await screen.findByText('Session Manager plugin', { selector: ANSWERED })).closest('li') as HTMLElement

    expect(within(row).getByText(/^Ask the administrator of the computer that runs .+ stop other accounts from changing \/usr\/local\/bin and its programs\. .+ from finding \/usr\/local\/bin\/session-manager-plugin\./)).toBeInTheDocument()
    expect(row).toHaveTextContent(REASON)
    expect(within(row).queryByText('Installed.')).not.toBeInTheDocument()
    // The mark is a warning, not the passed tick.
    const mark = row.firstElementChild as HTMLElement
    expect(mark).toHaveClass('bg-warn')
    expect(mark.querySelector('.lucide-triangle-alert')).not.toBeNull()
    expect(mark.querySelector('.lucide-check')).toBeNull()
    // Launch reads the same installed flag: the row is no failure and blocks nothing.
    expect(row.querySelectorAll('.lucide-x')).toHaveLength(0)
    expect(within(row).queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText(/Fix “Session Manager plugin” above/)).not.toBeInTheDocument()
  })
})
