import type { ComputerUsePermissions, ComputerUseSetupDoc, ComputerUseSetupState } from '../api/client'

type Overrides = Partial<Omit<ComputerUseSetupDoc, 'driver' | 'session' | 'capabilities'>> & {
  driver?: Partial<ComputerUseSetupDoc['driver']>
  session?: Partial<ComputerUseSetupDoc['session']>
  capabilities?: Partial<ComputerUseSetupDoc['capabilities']>
}

/** A complete setup document for tests: Windows, the built-in driver, in an
 *  interactive desktop session, unless the overrides say otherwise. Its steps are
 *  empty, so the page shows the built-in driver's walk for the platform it names. */
export function setupDoc(state: ComputerUseSetupState, overrides: Overrides = {}): ComputerUseSetupDoc {
  const { driver, session, capabilities, ...rest } = overrides
  return {
    state,
    platform: 'windows',
    driver: { kind: 'native', installed: true, ...driver },
    session: { kind: 'windows_interactive', detail: '', cause: '', ...session },
    capabilities: {
      observe_tree: true,
      screenshot: true,
      background_input: false,
      foreground_input: true,
      window_capture: true,
      ...capabilities,
    },
    limitations: [],
    steps: [],
    user_action: '',
    ...rest,
  }
}

/** The config payload's grant block (`GET /api/computer-use/config`
 *  `permissions`): both granted unless the overrides say otherwise. */
export function grants(overrides: Partial<ComputerUsePermissions> = {}): ComputerUsePermissions {
  return { accessibility: 'granted', screen_recording: 'granted', responsible: { kind: 'unknown', name: '' }, ...overrides }
}
