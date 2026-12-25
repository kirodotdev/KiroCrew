/**
 * Settings -> Remote Crew -> My Crews: a crew row's own gateway writes are
 * refused while the dashboard is offline. Connect, Disconnect, the on/off
 * switch, Start, Stop and the armed Delete / Remove dim, say why on the control
 * itself, and send no request; arming a confirm still works, since it writes
 * nothing. Save changes on a row's edit form and Add remote crew on the add
 * form refuse the same way, while opening either form stays live. Launch and
 * Launch another crew on the Set up a new Crew form refuse the same way. Online
 * the same row's writes go through. While the page's first socket is still
 * opening, the same controls refuse and keep their names, but say what the top
 * bar says (#53269).
 *
 * The panel runs real against a mocked api, so a refused click is proven by
 * the api mock never being called.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createConnectedTestStore, createTestStore, renderWithProviders } from './helpers'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { __resetErrorJournalForTests } from '../utils/errorReport'
import { __resetInstanceFailuresForTests } from '../utils/instanceFailureReport'
import { sseDisconnected } from '../store/dashboardSlice'
import en from '../i18n/locales/en.manual.json'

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
import { api } from '../api/client'

const OFFLINE_TITLE = 'Gateway offline — reconnect to manage remote crews'
const offlineName = (label: string) => `${label} disabled — gateway offline`

/** A socket that opened and dropped: the outage wording, not the first-socket "Connecting" one (#53269). */
function droppedStore() {
  const s = createTestStore()
  s.dispatch(sseDisconnected())
  return s
}

const HAND = 'build box'
// A machine the user added by hand, not connected: Connect is its main action.
const HAND_CREW = {
  id: 'hb1',
  name: HAND,
  connection_method: 'ssh' as const,
  ssh_host: 'build.example',
  ssm_target: '',
  aws_profile: '',
  aws_region: '',
  ssm_run_as: '',
  provisioner_id: '',
  remote_port: 5476,
  local_port: 0,
  ttl: '20h',
  remote_bin: '',
  was_connected: false,
  status: { instance_id: 'hb1', state: 'disconnected' as const },
}

const CLOUD = 'Kiro Crew Cloud (kc-3f9a)'
// A running crew this gateway launched, correlated to its launch by tag.
const CLOUD_CREW = {
  id: 'kc1',
  name: CLOUD,
  connection_method: 'ssm' as const,
  ssm_target: 'i-0abc123456789def0',
  ssh_host: '',
  aws_profile: '',
  aws_region: 'us-east-1',
  ssm_run_as: '',
  provisioner_id: 'aws_ec2',
  remote_port: 5476,
  local_port: 0,
  ttl: '20h',
  remote_bin: '',
  was_connected: true,
  status: { instance_id: 'kc1', state: 'connected' as const },
}
const DONE_JOB = {
  id: 'j-done', tag: 'kc-3f9a', instance_id: 'i-0abc123456789def0', profile: '', region: 'us-east-1',
  provider_id: 'aws_ec2',
  size_key: 'balanced', status: 'done' as const, steps: [], signin: null, created_at: 0, updated_at: 0,
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  __resetErrorJournalForTests()
  __resetInstanceFailuresForTests()
  vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [HAND_CREW, CLOUD_CREW] })
  vi.mocked(api.cloudProvisioners).mockResolvedValue({ provisioners: [] })
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [DONE_JOB] })
  vi.mocked(api.cloudLaunchStatus).mockResolvedValue(DONE_JOB as never)
  vi.mocked(api.cloudIdentity).mockResolvedValue({ identity: { account_type: 'BuilderId' }, suggested_target: { license: '', start_url: '', region: '' } } as never)
})

async function openRow(name: string): Promise<HTMLElement> {
  const row = (await screen.findByText(name)).closest('[data-crew-id]') as HTMLElement
  fireEvent.click(within(row).getByRole('button', { name: `Show details for ${name}` }))
  return row
}

/** Dimmed with the offline reason in its tooltip, and a click sends nothing. */
function expectRefused(button: HTMLElement) {
  expect(button).toBeDisabled()
  expect(button).toHaveAttribute('title', OFFLINE_TITLE)
  fireEvent.click(button)
}

describe('a crew row while the gateway is offline', () => {
  it('refuses Connect, the switch and the armed Remove on a hand-added crew', async () => {
    renderWithProviders(<RemoteCrewPanel />, { store: droppedStore() })
    const row = await openRow(HAND)

    expectRefused(within(row).getByRole('button', { name: offlineName('Connect') }))
    const toggle = within(row).getByRole('switch', { name: offlineName(`${HAND} enabled`) })
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(toggle.parentElement).toHaveAttribute('title', OFFLINE_TITLE)
    fireEvent.click(toggle)

    // Arming the confirm writes nothing, so it stays live; the confirm refuses.
    fireEvent.click(within(row).getByRole('button', { name: `Remove ${HAND}` }))
    expectRefused(within(row).getByRole('button', { name: offlineName(`Remove ${HAND}`) }))

    // A mutation calls the api after its own `onMutate` settles, so let any
    // started one run before asserting nothing was sent.
    await act(async () => {})
    expect(api.connectInstance).not.toHaveBeenCalled()
    expect(api.updateInstance).not.toHaveBeenCalled()
    expect(api.disconnectInstance).not.toHaveBeenCalled()
    expect(api.removeInstance).not.toHaveBeenCalled()
  })

  it('refuses Disconnect, Stop, Start and the armed Delete on a cloud crew', async () => {
    renderWithProviders(<RemoteCrewPanel />, { store: droppedStore() })
    const row = await openRow(CLOUD)

    expectRefused(within(row).getByRole('button', { name: offlineName('Disconnect') }))
    expectRefused(within(row).getByRole('button', { name: offlineName(`Stop ${CLOUD}`) }))
    expectRefused(within(row).getByRole('button', { name: offlineName(`Start ${CLOUD}`) }))

    fireEvent.click(within(row).getByRole('button', { name: `Delete ${CLOUD}` }))
    expectRefused(within(row).getByRole('button', { name: offlineName(`Confirm deleting “${CLOUD}”`) }))

    await act(async () => {})
    expect(api.disconnectInstance).not.toHaveBeenCalled()
    expect(api.cloudStop).not.toHaveBeenCalled()
    expect(api.cloudStart).not.toHaveBeenCalled()
    expect(api.cloudDestroy).not.toHaveBeenCalled()
  })
})

describe('the edit and add forms while the gateway is offline', () => {
  it('refuses Save changes on a crew row\'s edit form, while Cancel stays live', async () => {
    renderWithProviders(<RemoteCrewPanel />, { store: droppedStore() })
    const row = await openRow(HAND)

    // Opening the editor writes nothing, so it stays live; its Save refuses.
    fireEvent.click(within(row).getByRole('button', { name: 'Edit settings' }))
    const form = within(await screen.findByRole('group', { name: `Edit ${HAND}` }))
    fireEvent.change(form.getByRole('textbox', { name: 'Name' }), { target: { value: 'renamed box' } })
    expectRefused(form.getByRole('button', { name: offlineName('Save changes') }))
    expect(form.getByRole('button', { name: 'Cancel' })).toBeEnabled()

    await act(async () => {})
    expect(api.updateInstance).not.toHaveBeenCalled()
  })

  it('refuses Add remote crew on the add form', async () => {
    renderWithProviders(<RemoteCrewPanel />, { store: droppedStore() })
    await screen.findByText(HAND)

    // Opening the add form writes nothing, so it stays live; its Add refuses.
    fireEvent.click(screen.getByRole('button', { name: 'Add Crew' }))
    fireEvent.click(within(screen.getByRole('dialog', { name: 'Add a Crew' })).getByRole('button', { name: /Connect a machine you have/ }))
    const form = within(screen.getByRole('dialog', { name: 'Connect a machine you have' }))
    fireEvent.change(await form.findByRole('textbox', { name: 'Name' }), { target: { value: 'new box' } })
    fireEvent.change(form.getByRole('textbox', { name: 'SSH host / alias' }), { target: { value: 'new.example' } })
    expectRefused(form.getByRole('button', { name: offlineName('Add remote crew') }))

    await act(async () => {})
    expect(api.addInstance).not.toHaveBeenCalled()
  })
})

describe('the same writes while the first socket opens', () => {
  /** Refused and named as online, with the top bar's sentence in its tooltip. */
  function expectConnecting(control: HTMLElement) {
    expect(control).toHaveAttribute('aria-disabled', 'true')
    expect(control).toHaveAttribute('title', en.app.gateway_connecting)
    fireEvent.click(control)
  }

  it('a crew row\'s Connect, switch, Disconnect, Stop, Start and armed Remove and Delete say connecting', async () => {
    renderWithProviders(<RemoteCrewPanel />)
    const hand = await openRow(HAND)
    expectConnecting(within(hand).getByRole('button', { name: 'Connect' }))
    const toggle = within(hand).getByRole('switch', { name: `${HAND} enabled` })
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(toggle.parentElement).toHaveAttribute('title', en.app.gateway_connecting)
    fireEvent.click(toggle)
    fireEvent.click(within(hand).getByRole('button', { name: `Remove ${HAND}` }))
    // Online and connecting, the armed confirm in the row's header shares its
    // name with the details' Remove that armed it.
    const confirms = within(hand).getAllByRole('button', { name: `Remove ${HAND}` })
      .filter(b => !b.closest('[data-testid="crew-row-details"]'))
    expect(confirms).toHaveLength(1)
    expectConnecting(confirms[0])

    const cloud = await openRow(CLOUD)
    expectConnecting(within(cloud).getByRole('button', { name: 'Disconnect' }))
    expectConnecting(within(cloud).getByRole('button', { name: `Stop ${CLOUD}` }))
    expectConnecting(within(cloud).getByRole('button', { name: `Start ${CLOUD}` }))
    fireEvent.click(within(cloud).getByRole('button', { name: `Delete ${CLOUD}` }))
    expectConnecting(within(cloud).getByRole('button', { name: `Confirm deleting “${CLOUD}”` }))

    await act(async () => {})
    expect(api.connectInstance).not.toHaveBeenCalled()
    expect(api.updateInstance).not.toHaveBeenCalled()
    expect(api.removeInstance).not.toHaveBeenCalled()
    expect(api.disconnectInstance).not.toHaveBeenCalled()
    expect(api.cloudStop).not.toHaveBeenCalled()
    expect(api.cloudStart).not.toHaveBeenCalled()
    expect(api.cloudDestroy).not.toHaveBeenCalled()
  })

  it('Save changes on the edit form and Add remote crew on the add form say connecting', async () => {
    renderWithProviders(<RemoteCrewPanel />)
    const row = await openRow(HAND)
    fireEvent.click(within(row).getByRole('button', { name: 'Edit settings' }))
    const edit = within(await screen.findByRole('group', { name: `Edit ${HAND}` }))
    fireEvent.change(edit.getByRole('textbox', { name: 'Name' }), { target: { value: 'renamed box' } })
    expectConnecting(edit.getByRole('button', { name: 'Save changes' }))

    fireEvent.click(screen.getByRole('button', { name: 'Add Crew' }))
    fireEvent.click(within(screen.getByRole('dialog', { name: 'Add a Crew' })).getByRole('button', { name: /Connect a machine you have/ }))
    const add = within(screen.getByRole('dialog', { name: 'Connect a machine you have' }))
    fireEvent.change(await add.findByRole('textbox', { name: 'Name' }), { target: { value: 'new box' } })
    fireEvent.change(add.getByRole('textbox', { name: 'SSH host / alias' }), { target: { value: 'new.example' } })
    expectConnecting(add.getByRole('button', { name: 'Add remote crew' }))

    await act(async () => {})
    expect(api.updateInstance).not.toHaveBeenCalled()
    expect(api.addInstance).not.toHaveBeenCalled()
  })
})

describe('the launch form while the gateway is offline', () => {
  const AWS_EC2_ROW = {
    id: 'aws_ec2', kind: 'aws_ec2', label: 'AWS EC2 in your own account', posix_only: true,
    steps: [{ key: 'preflight', label: 'Check your AWS setup' }, { key: 'provision', label: 'Create the instance' }],
  }
  const PREFLIGHT_OK = {
    reachable: true, account: '1234•••7890', arn: 'arn:aws:iam::x:user/dev',
    ec2_reachable: true, cloudformation_reachable: true, ssm_reachable: true,
    session_manager_plugin: true, note: '', detail: '',
  }
  const LAUNCHED = { ...DONE_JOB, id: 'j-new', tag: 'kc-4d10', instance_id: 'i-0new' }

  beforeEach(() => {
    vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [] })
    vi.mocked(api.cloudProvisioners).mockResolvedValue({ provisioners: [AWS_EC2_ROW] } as never)
    vi.mocked(api.cloudPreflight).mockResolvedValue(PREFLIGHT_OK as never)
    vi.mocked(api.cloudLaunch).mockResolvedValue(LAUNCHED as never)
    vi.mocked(api.cloudLaunchStatus).mockResolvedValue(LAUNCHED as never)
  })

  async function openSetup() {
    await screen.findByText(HAND)
    fireEvent.click(screen.getByRole('button', { name: 'Add Crew' }))
    fireEvent.click(within(screen.getByRole('dialog', { name: 'Add a Crew' })).getByRole('button', { name: /Set up a new Crew/ }))
    // Every check passed, so only the connection can hold Launch off.
    await screen.findByText('Ready in about 6 minutes.')
  }

  it('refuses Launch on the Set up a new Crew form', async () => {
    renderWithProviders(<RemoteCrewPanel />, { store: droppedStore() })
    await openSetup()

    expectRefused(screen.getByRole('button', { name: offlineName('Launch') }))

    await act(async () => {})
    expect(api.cloudLaunch).not.toHaveBeenCalled()
  })

  it('says connecting on Launch while the first socket opens', async () => {
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup()

    const launch = screen.getByRole('button', { name: 'Launch' })
    expect(launch).toBeDisabled()
    expect(launch).toHaveAttribute('title', en.app.gateway_connecting)
    fireEvent.click(launch)

    await act(async () => {})
    expect(api.cloudLaunch).not.toHaveBeenCalled()
  })

  it('refuses Launch another crew when the gateway drops after a launch', async () => {
    const store = createConnectedTestStore()
    renderWithProviders(<RemoteCrewPanel />, { store })
    await openSetup()
    const launch = screen.getByRole('button', { name: 'Launch' })
    await waitFor(() => expect(launch).toBeEnabled())
    fireEvent.click(launch)
    await screen.findByRole('button', { name: 'Launch another crew' })
    expect(api.cloudLaunch).toHaveBeenCalledTimes(1)

    act(() => { store.dispatch(sseDisconnected(null)) })
    expectRefused(screen.getByRole('button', { name: offlineName('Launch another crew') }))

    await act(async () => {})
    expect(api.cloudLaunch).toHaveBeenCalledTimes(1)
  })
})

describe('a crew row while the gateway is connected', () => {
  it('connects and disconnects as before', async () => {
    vi.mocked(api.connectInstance).mockResolvedValue({ instance_id: 'hb1', state: 'connected' } as never)
    vi.mocked(api.disconnectInstance).mockResolvedValue({} as never)
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })

    const hand = (await screen.findByText(HAND)).closest('[data-crew-id]') as HTMLElement
    const connect = within(hand).getByRole('button', { name: 'Connect' })
    expect(connect).not.toHaveAttribute('title')
    await u.click(connect)
    await waitFor(() => expect(api.connectInstance).toHaveBeenCalledWith('hb1'))

    const cloud = await openRow(CLOUD)
    await u.click(within(cloud).getByRole('button', { name: 'Disconnect' }))
    await waitFor(() => expect(api.disconnectInstance).toHaveBeenCalledWith('kc1'))
  })
})
