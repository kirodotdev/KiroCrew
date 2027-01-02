import { describe, it, expect, afterEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import type { ComputerUseSetupDoc } from '../../api/client'
import { grants, setupDoc } from '../../test/computerUseSetupFixtures'
import type { ComputerUseConfigData } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { permissionPollInterval } from './ComputerUsePanel'
import {
  GRANT_POLL_MAX_MS,
  GRANT_POLL_MS,
  PANE_URL,
  SETUP_POLL_MAX_MS,
  SETUP_POLL_MS,
  SETUP_STATES,
  ASK_LABEL,
  STEP_ACTION_LABEL,
  canAskForGrant,
  checkFailedKey,
  grantPollInterval,
  grantStep,
  holderName,
  macosCheckPassed,
  namesRetiredDriver,
  openScreenRecordingWatch,
  permissionStep,
  problemText,
  readinessFor,
  retriesCheck,
  runsDesktopCheck,
  sawScreenRecordingTurnOn,
  setupPollInterval,
  stepsFor,
  viewFor,
  waitExpired,
  watchScreenRecording,
} from './computerUseSetup'

describe('computerUseSetup', () => {
  it.each([
    ['this_app', 'Kiro Crew', 'Kiro Crew'],
    ['terminal', 'iTerm', 'iTerm'],
    ['other_app', 'Some Editor', 'Some Editor'],
    ['program', 'sshd-keygen-wrapper', 'sshd-keygen-wrapper'],
    // A self answer names no holder: no app takes the grants then.
    ['self', 'Kiro Crew', ''],
    ['self', '', ''],
    ['terminal', '', ''],
    ['unknown', 'Terminal', ''],
    ['toString', 'Terminal', ''],
  ])('reads %s named %j as holder %j', (kind, name, holder) => {
    expect(holderName({ kind, name })).toBe(holder)
  })

  it('names no holder for a payload without the responsible block', () => {
    expect(holderName(undefined)).toBe('')
  })

  describe('the permission step table', () => {
    const K = (key: string) => `pages.settings.computerUseSetup.${key}`
    const STEPS = ['accessibility', 'screen_recording', 'restart'] as const
    const ANSWERS = [
      { kind: 'this_app', name: 'Kiro Crew' },
      { kind: 'terminal', name: 'Terminal' },
      { kind: 'other_app', name: 'Some Editor' },
      { kind: 'program', name: 'sshd-keygen-wrapper' },
      { kind: 'self', name: 'Python' },
      { kind: 'self', name: '' },
      { kind: 'unknown', name: '' },
      { kind: 'terminal', name: '' },
      { kind: 'toString', name: 'Terminal' },
    ]
    const EVERY = STEPS.flatMap(step => [...ANSWERS, undefined].flatMap(responsible => [true, false].map(ask => [step, responsible, ask] as const)))

    // Every step, every answer, the ask offered or not: a heading that asks for a
    // restart offers Close alone, and a heading that asks to turn a grant on offers
    // no Close. Only Run check runs the check, so no other action is labelled so.
    it.each(EVERY)('keeps the %s step for %j (ask offered: %s) to one thing to do', (step, responsible, ask) => {
      const got = permissionStep(step, responsible, ask)
      const actions = [got.primary, got.secondary].filter(Boolean)
      const restartTitle = [K('permission_title_restart'), K('permission_title_restart_named'), K('permission_title_self')].includes(got.title.key)
      expect(restartTitle).toBe(got.need !== 'grant')
      // Only a self answer starts Kiro Crew again, on every step; no other answer does.
      expect(got.need === 'start_again').toBe(responsible?.kind === 'self')
      expect(got.title.key === K('permission_title_self')).toBe(responsible?.kind === 'self')
      if (got.need === 'reopen') expect(step).toBe('restart')
      if (got.need === 'grant') {
        expect(actions).not.toContain('close')
        expect(actions).toContain('open_settings')
        expect(got.line).toBe('grant_answer')
      } else {
        expect(actions).toEqual(['close'])
        expect(got.line).toBe('restart_cost')
      }
      // The ask is only where it is offered, never on the restart step.
      if (actions.includes('ask')) expect([step === 'restart', ask]).toEqual([false, true])
      expect(new Set(actions).size).toBe(actions.length)
    })

    // Read from the registry itself, so a new action needs no edit here: every
    // action the table offers has a label, no two share one, and only Run check is
    // labelled as the check.
    it('labels each action once, and only Run check as the check', () => {
      const labels = [...Object.entries(STEP_ACTION_LABEL), ...Object.entries(ASK_LABEL)]
      expect(labels.length).toBeGreaterThan(0)
      // Each label is a catalog string, not empty and not the bare key.
      for (const [, key] of labels) {
        expect(i18nT(key)).not.toBe(key)
        expect(i18nT(key).trim()).not.toBe('')
      }
      expect(new Set(labels.map(([, key]) => key)).size).toBe(labels.length)
      expect(new Set(labels.map(([, key]) => i18nT(key))).size).toBe(labels.length)
      expect(labels.filter(([, key]) => key === K('verify_action')).map(([action]) => action)).toEqual(['run_check'])
      for (const [step, responsible, ask] of EVERY) {
        const got = permissionStep(step, responsible, ask)
        for (const action of [got.primary, got.secondary]) if (action !== null && action !== 'ask') expect(Object.keys(STEP_ACTION_LABEL)).toContain(action)
      }
    })

    const TERMINAL = { kind: 'terminal', name: 'Terminal' }
    it.each([
      // A named holder, the ask offered: the ask first, the pane beside it, and why that app.
      ['accessibility', TERMINAL, true, 'grant', K('permission_title_accessibility_named'), { name: 'Terminal' }, 'grant_answer', K('holder_hint'), 'ask', 'open_settings'],
      ['accessibility', TERMINAL, false, 'grant', K('permission_title_accessibility_named'), { name: 'Terminal' }, 'grant_answer', K('holder_hint'), 'open_settings', 'run_check'],
      ['screen_recording', TERMINAL, true, 'grant', K('permission_title_screen_recording_named'), { name: 'Terminal' }, 'grant_answer', K('holder_hint'), 'ask', 'open_settings'],
      ['accessibility', { kind: 'program', name: 'sshd-keygen-wrapper' }, false, 'grant', K('permission_title_accessibility_named'), { name: 'sshd-keygen-wrapper' }, 'grant_answer', K('holder_hint'), 'open_settings', 'run_check'],
      // The desktop app is Kiro Crew's own: no hint.
      ['accessibility', { kind: 'this_app', name: 'Kiro Crew' }, true, 'grant', K('permission_title_accessibility_named'), { name: 'Kiro Crew' }, 'grant_answer', null, 'ask', 'open_settings'],
      ['screen_recording', { kind: 'this_app', name: 'Kiro Crew' }, false, 'grant', K('permission_title_screen_recording_named'), { name: 'Kiro Crew' }, 'grant_answer', null, 'open_settings', 'run_check'],
      // No holder named: where that app shows, and no ask.
      ['accessibility', { kind: 'unknown', name: '' }, true, 'grant', K('permission_title_accessibility'), undefined, 'grant_answer', K('holder_hint_unknown'), 'open_settings', 'run_check'],
      ['screen_recording', undefined, false, 'grant', K('permission_title_screen_recording'), undefined, 'grant_answer', K('holder_hint_unknown'), 'open_settings', 'run_check'],
      ['accessibility', { kind: 'admin', name: 'Terminal' }, false, 'grant', K('permission_title_accessibility'), undefined, 'grant_answer', K('holder_hint_unknown'), 'open_settings', 'run_check'],
      // The restart step: quit and reopen the holder, or the app that started Kiro Crew.
      ['restart', TERMINAL, true, 'reopen', K('permission_title_restart_named'), { name: 'Terminal' }, 'restart_cost', null, 'close', null],
      ['restart', { kind: 'this_app', name: 'Kiro Crew' }, false, 'reopen', K('permission_title_restart_named'), { name: 'Kiro Crew' }, 'restart_cost', null, 'close', null],
      ['restart', { kind: 'unknown', name: '' }, false, 'reopen', K('permission_title_restart'), undefined, 'restart_cost', K('holder_hint'), 'close', null],
      ['restart', { kind: 'admin', name: 'Terminal' }, false, 'reopen', K('permission_title_restart'), undefined, 'restart_cost', K('holder_hint'), 'close', null],
      // A self answer: no app can take the grant, so every step is the fix, and the
      // program it names (the live parent, a Python nobody can quit) is never the app
      // to reopen.
      ['accessibility', { kind: 'self', name: 'Python' }, true, 'start_again', K('permission_title_self'), undefined, 'restart_cost', null, 'close', null],
      ['screen_recording', { kind: 'self', name: 'Python' }, false, 'start_again', K('permission_title_self'), undefined, 'restart_cost', null, 'close', null],
      ['restart', { kind: 'self', name: 'Python' }, false, 'start_again', K('permission_title_self'), undefined, 'restart_cost', null, 'close', null],
      ['accessibility', { kind: 'self', name: 'Kiro Crew' }, false, 'start_again', K('permission_title_self'), undefined, 'restart_cost', null, 'close', null],
      ['accessibility', { kind: 'self', name: '' }, true, 'start_again', K('permission_title_self'), undefined, 'restart_cost', null, 'close', null],
      ['restart', { kind: 'self', name: '' }, false, 'start_again', K('permission_title_self'), undefined, 'restart_cost', null, 'close', null],
    ] as const)('reads the %s step for %j (ask offered: %s) as %s', (step, responsible, ask, need, key, vars, line, hint, primary, secondary) => {
      expect(permissionStep(step, responsible, ask)).toEqual({ need, title: vars ? { key, vars } : { key }, line, instead: null, hint, primary, secondary })
    })

    // Another app started the desktop app, which started the gateway: a visible line says why the heading names it and
    // that opening Kiro Crew directly is the other way out, so no tip repeats it. The
    // restart step keeps its one line.
    it.each([
      ['accessibility', false, 'open_settings', 'run_check'],
      ['accessibility', true, 'ask', 'run_check'],
      ['screen_recording', false, 'open_settings', 'run_check'],
      ['screen_recording', true, 'ask', 'run_check'],
    ] as const)('says why the %s step names another app (ask offered: %s), with Run check after a failed check', (step, ask, primary, secondary) => {
      // A browser, or a window on a gateway this app did not start: quitting it ends nothing there.
      expect(permissionStep(step, { kind: 'other_app', name: 'Some Launcher', app_started_gateway: true }, false)).toMatchObject({ instead: null, hint: K('holder_hint') })
      const got = permissionStep(step, { kind: 'other_app', name: 'Some Launcher', app_started_gateway: true }, ask, { checkFailed: true, ownsGateway: true })
      expect(got).toMatchObject({ instead: K('open_directly'), hint: K('holder_hint'), primary, secondary })
      expect(permissionStep('restart', { kind: 'other_app', name: 'Some Launcher', app_started_gateway: true }, ask, { ownsGateway: true }).instead).toBeNull()
      // A gateway the app did not start, or not known: quitting the app leaves it, so the hint stays.
      expect(permissionStep(step, { kind: 'other_app', name: 'Some Launcher' }, false, { ownsGateway: true })).toMatchObject({ instead: null, hint: K('holder_hint') })
      // No other kind gets the line, whoever started the gateway.
      for (const kind of ['this_app', 'terminal', 'program', 'self', 'unknown']) {
        expect(permissionStep(step, { kind, name: 'Some Launcher', app_started_gateway: true }, ask, { ownsGateway: true }).instead).toBeNull()
      }
    })
  })

  it("gives a problem's own reason, never the backend's next step after it", () => {
    const doc = setupDoc('error', {
      problem: { code: 'action_failed', message: 'the click did not land', recoverable: true },
      user_action: 'Run the desktop check.',
    })
    expect(problemText(doc, null)).toBe('the click did not land')
    expect(problemText(setupDoc('ready', { user_action: 'Run the desktop check.' }), null)).toBeNull()
  })

  it("reads a failed check on the built-in macOS driver as one step, and keeps every other check's reason", () => {
    const failed = (platform: ComputerUseSetupDoc['platform'], kind: 'native' | 'none', more: { no_window?: boolean } = {}) =>
      setupDoc('error', {
        platform,
        driver: { kind },
        problem: { code: 'verify_failed', message: "the accessibility tree of 'Finder' holds no controls", recoverable: true, ...more },
      })
    const step = 'Open a window in another app for the check to read, then run the check.'
    expect(checkFailedKey(failed('macos', 'native'))).toBe('pages.settings.computerUseSetup.verify_failed_macos')
    expect(problemText(failed('macos', 'native'), null, step)).toBe(step)
    // While a grant reads missing, the grant is the fix, so nothing asks for a window.
    for (const missing of ['accessibility', 'screen_recording', 'restart'] as const) {
      expect(problemText(failed('macos', 'native'), missing, step)).toBeNull()
      // A check that found no window needs one, whatever the reading, which can be wrong.
      const noWindow = failed('macos', 'native', { no_window: true })
      expect(checkFailedKey(noWindow)).toBe('pages.settings.computerUseSetup.verify_failed_macos')
      expect(problemText(noWindow, missing, step)).toBe(step)
      // Any other problem is not the grant's, so it still shows there.
      const unsaved = setupDoc('not_configured', { platform: 'macos', driver: { kind: 'native' }, problem: { code: 'action_failed', message: 'the record could not be written', recoverable: true } })
      expect(problemText(unsaved, missing)).toBe('the record could not be written')
    }
    // The built-in Linux driver's reason names what to fix, so it stays.
    for (const doc of [failed('linux', 'native'), failed('macos', 'none')]) {
      expect(checkFailedKey(doc)).toBeNull()
      expect(problemText(doc, null, step)).toBe("the accessibility tree of 'Finder' holds no controls")
    }
    // Another problem on a Mac keeps its own text.
    const other = setupDoc('error', { platform: 'macos', driver: { kind: 'native' }, problem: { code: 'action_failed', message: 'x', recoverable: true } })
    expect(checkFailedKey(other)).toBeNull()
    expect(problemText(other, null, step)).toBe('x')
  })

  it('reads a Mac check that had not ended as its own step, never as the grants', () => {
    const waiting = setupDoc('error', {
      platform: 'macos',
      session: { kind: 'aqua' },
      driver: { kind: 'native' },
      steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
      problem: { code: 'verify_waiting', message: 'the check did not finish within 20 seconds', recoverable: true },
    })
    const step = 'Answer the question macOS shows, then run the check.'
    expect(checkFailedKey(waiting)).toBe('pages.settings.computerUseSetup.verify_waiting_macos')
    expect(problemText(waiting, null, step)).toBe(step)
    // Whatever the probe reads, a check waiting on macOS is not a grant step.
    for (const reading of [grants(), grants({ accessibility: 'missing' }), grants({ screen_recording: 'missing' })]) {
      expect(grantStep(waiting, reading, true)).toBeNull()
      expect(viewFor(waiting, reading)).toBe('error')
      expect(readinessFor(waiting, reading)).toBe('attention')
    }
    // Only the built-in macOS driver records a waiting check; elsewhere the reason stays.
    expect(checkFailedKey({ ...waiting, platform: 'linux' })).toBeNull()
  })

  it('retries the check for a check that failed or had not ended, and for nothing else', () => {
    const withCode = (code: string) => setupDoc('error', { problem: { code, message: 'x', recoverable: true } })
    expect(retriesCheck(withCode('verify_failed'))).toBe(true)
    expect(retriesCheck(withCode('verify_waiting'))).toBe(true)
    for (const code of ['action_failed', 'status_unreadable', 'no_desktop_session', 'toString']) expect(retriesCheck(withCode(code))).toBe(false)
    expect(retriesCheck(setupDoc('ready'))).toBe(false)
  })

  it('reads a passed check only on the built-in macOS driver at Ready', () => {
    const MAC = { platform: 'macos' as const, session: { kind: 'aqua' as const }, driver: { kind: 'native' as const } }
    expect(macosCheckPassed(setupDoc('ready', MAC))).toBe(true)
    for (const doc of [
      setupDoc('not_configured', { ...MAC, steps: [{ id: 'verify', status: 'current' }] }),
      setupDoc('validating', MAC),
      setupDoc('error', { ...MAC, problem: { code: 'verify_failed', message: 'x', recoverable: true } }),
      setupDoc('error', { ...MAC, problem: { code: 'verify_waiting', message: 'x', recoverable: true } }),
      setupDoc('ready', { platform: 'linux', driver: { kind: 'native' } }),
      setupDoc('ready', { platform: 'macos', driver: { kind: 'none', installed: false } }),
    ]) {
      expect(macosCheckPassed(doc)).toBe(false)
    }
  })

  it('covers every contract state with a view', () => {
    expect(new Set(SETUP_STATES).size).toBe(SETUP_STATES.length)
    for (const state of SETUP_STATES) expect(viewFor(setupDoc(state))).toBeTruthy()
  })

  it('a driver that was never checked asks for the check', () => {
    const fresh = setupDoc('not_configured', {
      platform: 'linux',
      steps: [
        { id: 'verify', status: 'current' },
        { id: 'ready', status: 'pending' },
      ],
    })
    expect(viewFor(fresh)).toBe('verify')
    expect(viewFor(setupDoc('not_configured', { platform: 'linux' }))).toBe('verify')
  })

  it('a headless Linux gateway asks for a desktop session, not a driver restart', () => {
    // The backend reports no desktop session as temporarily_unavailable.
    const headless = setupDoc('temporarily_unavailable', {
      platform: 'linux',
      session: { kind: 'none' },
      problem: { code: 'no_desktop_session', message: 'no DISPLAY or WAYLAND_DISPLAY', recoverable: true },
    })
    expect(viewFor(headless)).toBe('no_desktop')
    expect(viewFor(setupDoc('temporarily_unavailable', { platform: 'windows', session: { kind: 'session0' } }))).toBe('session0')
    // A driver that stopped answering inside a desktop session, and a status read
    // that timed out before any platform was known, stay "not answering".
    expect(viewFor(setupDoc('temporarily_unavailable', { platform: 'linux', session: { kind: 'x11' } }))).toBe('unavailable')
    expect(viewFor(setupDoc('temporarily_unavailable', { platform: 'unknown', session: { kind: 'none' } }))).toBe('unavailable')
    // Unsupported never comes from a missing session: no native Linux driver is not a desktop problem.
    expect(viewFor(setupDoc('unsupported', { platform: 'linux', session: { kind: 'none' }, driver: { kind: 'native' } }))).toBe('unsupported')
  })

  it('runs a desktop check on the built-in Linux and macOS drivers only', () => {
    expect(runsDesktopCheck(setupDoc('ready', { platform: 'linux' }))).toBe(true)
    expect(runsDesktopCheck(setupDoc('ready', { platform: 'macos' }))).toBe(true)
    expect(runsDesktopCheck(setupDoc('ready', { platform: 'windows' }))).toBe(false)
    expect(runsDesktopCheck(setupDoc('error', { platform: 'linux', driver: { kind: 'none' } }))).toBe(false)
  })

  it('only the ready state maps to the ready view', () => {
    for (const state of SETUP_STATES) {
      expect(viewFor(setupDoc(state)) === 'ready').toBe(state === 'ready')
    }
  })

  it('pins the two pane URLs to the desktop allowlist', () => {
    const allowlist = readFileSync(resolve(__dirname, '../../../electron/external-scheme.js'), 'utf8')
    expect(allowlist).toContain(PANE_URL.accessibility)
    expect(allowlist).toContain(PANE_URL.screen_recording)
  })

  describe('setupPollInterval', () => {
    const t0 = 1_000_000
    it('polls moving states, inside the bound only', () => {
      expect(setupPollInterval('validating', t0, t0)).toBe(SETUP_POLL_MS)
      expect(setupPollInterval('validating', t0, t0 + SETUP_POLL_MAX_MS)).toBe(false)
    })
    it('never polls a resting state', () => {
      for (const state of ['disabled', 'not_configured', 'ready', 'error', 'unsupported', 'temporarily_unavailable'] as const) {
        expect(setupPollInterval(state, t0, t0)).toBe(false)
      }
      expect(setupPollInterval(undefined, t0, t0)).toBe(false)
    })
    it('waitExpired agrees with the poll bound', () => {
      expect(waitExpired('validating', t0, t0 + SETUP_POLL_MAX_MS - 1)).toBe(false)
      expect(waitExpired('validating', t0, t0 + SETUP_POLL_MAX_MS)).toBe(true)
      expect(waitExpired('ready', t0, t0 + 10 * SETUP_POLL_MAX_MS)).toBe(false)
    })
  })

  it('falls back to the driver walk when the document carries no steps', () => {
    expect(stepsFor(setupDoc('error', { platform: 'linux' })).map(s => s.id)).toEqual(['verify', 'ready'])
    expect(stepsFor(setupDoc('error')).map(s => s.id)).toEqual(['ready'])
    expect(stepsFor(setupDoc('error', { platform: 'macos' })).map(s => s.id)).toEqual(['verify', 'ready'])
  })

  it('leaves out a step an older gateway names that this page has no label for', () => {
    const stale = setupDoc('not_configured', {
      platform: 'linux',
      steps: [
        { id: 'install', status: 'done' },
        { id: 'session', status: 'done' },
        { id: 'verify', status: 'current' },
        { id: 'ready', status: 'pending' },
      ] as unknown as ComputerUseSetupDoc['steps'],
    })
    expect(stepsFor(stale).map(s => s.id)).toEqual(['verify', 'ready'])
    const onlyOld = setupDoc('error', { steps: [{ id: 'install', status: 'failed' }] as unknown as ComputerUseSetupDoc['steps'] })
    expect(stepsFor(onlyOld).map(s => s.id)).toEqual(['ready'])
  })

  it.each<[ComputerUseSetupDoc['platform'], string[]]>([
    ['linux', ['verify', 'ready']],
    ['windows', ['ready']],
    ['macos', ['verify', 'ready']],
  ])('an early error on %s, which names no driver, walks the built-in driver', (platform, walk) => {
    const doc = setupDoc('error', { platform, driver: { kind: 'none', installed: false } })
    expect(stepsFor(doc).map(s => s.id)).toEqual(walk)
  })

  it.each([
    ['plain ready', setupDoc('ready'), grants(), 'ready'],
    ['ready with a problem', setupDoc('ready', { problem: { code: 'action_failed', message: 'x', recoverable: true } }), grants(), 'attention'],
    // A passed check wins over the probe's reading, which is advisory.
    [
      'built-in macOS checked, a permission reads missing',
      setupDoc('ready', { platform: 'macos', driver: { kind: 'native' } }),
      grants({ accessibility: 'missing' }),
      'ready',
    ],
    [
      'built-in macOS checked, screen recording reads missing',
      setupDoc('ready', { platform: 'macos', driver: { kind: 'native' } }),
      grants({ screen_recording: 'missing' }),
      'ready',
    ],
    [
      'built-in macOS at the check, a permission missing',
      setupDoc('not_configured', { platform: 'macos', driver: { kind: 'native' }, steps: [{ id: 'verify', status: 'current' }] }),
      grants({ accessibility: 'missing' }),
      'needs_permission',
    ],
    [
      'built-in macOS, both unknown',
      setupDoc('ready', { platform: 'macos', driver: { kind: 'native' } }),
      grants({ accessibility: 'unknown', screen_recording: 'unknown' }),
      'ready',
    ],
    // The grant rows belong to the built-in macOS driver only.
    ['Windows, a grant reads missing', setupDoc('ready'), grants({ accessibility: 'missing' }), 'ready'],
    ['disabled', setupDoc('disabled'), grants(), 'off'],
    ['not configured', setupDoc('not_configured'), grants(), 'needs_setup'],
    ['error', setupDoc('error', { problem: { code: 'verify_failed', message: 'x', recoverable: true } }), grants(), 'attention'],
  ] as const)('derives the badge for %s', (_name, doc, permissions, want) => {
    expect(readinessFor(doc, permissions)).toBe(want)
  })

  it('summarizes readiness for the status card', () => {
    expect(readinessFor(setupDoc('disabled'), grants())).toBe('off')
    expect(readinessFor(setupDoc('ready'), grants())).toBe('ready')
    expect(readinessFor(setupDoc('unsupported'), grants())).toBe('unavailable')
    expect(readinessFor(setupDoc('unsupported', { platform: 'macos' }), grants())).toBe('unavailable')
    expect(readinessFor(setupDoc('temporarily_unavailable'), grants())).toBe('attention')
    expect(readinessFor(setupDoc('validating'), grants())).toBe('needs_setup')
  })

  it('reads a state an older gateway names as an error, never as a step to take', () => {
    for (const state of ['installing', 'install_failed'] as unknown as ComputerUseSetupDoc['state'][]) {
      const stale = setupDoc(state, { driver: { kind: 'upstream' as 'native' } })
      expect(viewFor(stale)).toBe('error')
      expect(readinessFor(stale, grants())).toBe('attention')
      expect(setupPollInterval(state, 0, 0)).toBe(false)
    }
  })

  it("reads an older gateway's retired driver as an error in every state, with the badge off while it is off", () => {
    for (const platform of ['linux', 'windows', 'macos'] as const) {
      for (const state of SETUP_STATES) {
        const stale = setupDoc(state, { platform, driver: { kind: 'upstream' as 'native' } })
        expect(namesRetiredDriver(stale)).toBe(true)
        expect(viewFor(stale, grants({ accessibility: 'missing' }))).toBe('error')
        expect(readinessFor(stale, grants({ accessibility: 'missing' }))).toBe(state === 'disabled' ? 'off' : 'attention')
      }
    }
  })

  it('tells an older gateway with no driver to name from this one by its progress key', () => {
    for (const state of ['error', 'temporarily_unavailable'] as const) {
      const unread = setupDoc(state, { driver: { kind: 'none', installed: false } })
      expect(namesRetiredDriver(unread)).toBe(false)
      const older = { ...unread, progress: { last_step: '' } } as ComputerUseSetupDoc
      expect(namesRetiredDriver(older)).toBe(true)
      expect(viewFor(older)).toBe('error')
    }
    // An older gateway on its built-in driver keeps every step: they act on that driver.
    const builtIn = { ...setupDoc('not_configured', { platform: 'linux' }), progress: { last_step: '' } } as ComputerUseSetupDoc
    expect(namesRetiredDriver(builtIn)).toBe(false)
    expect(viewFor(builtIn)).toBe('verify')
  })

  describe('the macOS permission steps', () => {
    const MAC = { platform: 'macos' as const, session: { kind: 'aqua' as const }, driver: { kind: 'native' as const } }
    const atCheck = setupDoc('not_configured', { ...MAC, steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }] })
    const failedCheck = setupDoc('error', {
      ...MAC,
      steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
      problem: { code: 'verify_failed', message: 'no window', recoverable: true },
    })
    const ready = setupDoc('ready', MAC)

    it('asks for Accessibility first, then Screen Recording, at the check or after a failed one', () => {
      for (const doc of [atCheck, failedCheck]) {
        expect(grantStep(doc, grants({ accessibility: 'missing', screen_recording: 'missing' }))).toBe('accessibility')
        expect(grantStep(doc, grants({ screen_recording: 'missing' }))).toBe('screen_recording')
        expect(grantStep(doc, grants())).toBe(null)
        // A reading the probe could not make is not a missing grant.
        expect(grantStep(doc, grants({ accessibility: 'unknown', screen_recording: 'unknown' }))).toBe(null)
      }
      expect(grantStep(atCheck, undefined)).toBe(null)
    })

    it('lets a passed check win over a grant the probe reads missing', () => {
      for (const reading of [grants({ accessibility: 'missing' }), grants({ screen_recording: 'missing' }), grants({ accessibility: 'missing', screen_recording: 'missing' })]) {
        expect(grantStep(ready, reading)).toBe(null)
        expect(viewFor(ready, reading)).toBe('ready')
        expect(readinessFor(ready, reading)).toBe('ready')
      }
    })

    it('asks for Screen Recording while the gateway may not record the screen, after a passed check too', () => {
      for (const doc of [atCheck, failedCheck, ready]) {
        // Allowed, but not for the gateway that runs: it takes a restart.
        expect(grantStep(doc, grants({ may_record: false }))).toBe('restart')
        for (const screen_recording of ['missing', 'unknown']) {
          expect(grantStep(doc, grants({ may_record: false, screen_recording }))).toBe('screen_recording')
        }
        expect(readinessFor(doc, grants({ may_record: false }))).toBe('needs_restart')
        expect(readinessFor(doc, grants({ may_record: false, screen_recording: 'missing' }))).toBe('needs_permission')
        expect(viewFor(doc, grants({ may_record: false }))).toBe('permission')
        expect(grantStep(doc, grants({ may_record: true }))).toBe(null)
      }
      // The probe's Accessibility stays advice after a passed check.
      expect(grantStep(atCheck, grants({ may_record: false, accessibility: 'missing' }))).toBe('accessibility')
      expect(grantStep(ready, grants({ may_record: false, accessibility: 'missing' }))).toBe('restart')
      expect(grantStep(setupDoc('validating', MAC), grants({ may_record: false }))).toBe(null)
      expect(sawScreenRecordingTurnOn(openScreenRecordingWatch(1000), grants({ may_record: false }))).toBe(true)
      expect(sawScreenRecordingTurnOn(openScreenRecordingWatch(1000), grants({ may_record: false, screen_recording: 'missing' }))).toBe(false)
      // What the dialog saw before asks for no restart of a gateway that may record by now.
      expect(sawScreenRecordingTurnOn({ ...openScreenRecordingWatch(1000), sawMissing: true }, grants({ may_record: true }))).toBe(false)
    })

    it('shows the restart step only at the check, after the dialog saw Screen Recording turn on', () => {
      expect(grantStep(atCheck, grants(), true)).toBe('restart')
      expect(grantStep(failedCheck, grants(), true)).toBe('restart')
      expect(grantStep(atCheck, grants(), false)).toBe(null)
      // After a passed check, the process that captures already holds the grant.
      expect(grantStep(ready, grants(), true)).toBe(null)
      // A missing grant still comes first.
      expect(grantStep(atCheck, grants({ accessibility: 'missing' }), true)).toBe('accessibility')
      // Screen Recording that went back to unknown is not a grant to restart for.
      expect(grantStep(atCheck, grants({ screen_recording: 'unknown' }), true)).toBe(null)
    })

    it('leaves every other document to its own view', () => {
      const missing = grants({ accessibility: 'missing', screen_recording: 'missing' })
      const others = [
        // A check that is running keeps its spinner.
        setupDoc('validating', { ...MAC, steps: [{ id: 'verify', status: 'current' }] }),
        setupDoc('disabled', MAC),
        setupDoc('temporarily_unavailable', { ...MAC, session: { kind: 'none' } }),
        setupDoc('error', { ...MAC, problem: { code: 'status_unreadable', message: 'x', recoverable: true } }),
        setupDoc('ready', { ...MAC, problem: { code: 'action_failed', message: 'x', recoverable: true } }),
        // The grant rows belong to the built-in macOS driver only.
        setupDoc('ready'),
        setupDoc('ready', { platform: 'linux' }),
        setupDoc('unsupported', { platform: 'macos', driver: { kind: 'none', installed: false } }),
        setupDoc('ready', { platform: 'macos', driver: { kind: 'none', installed: false } }),
        // Not configured anywhere but at the check.
        setupDoc('not_configured', { ...MAC, steps: [{ id: 'verify', status: 'pending' }, { id: 'ready', status: 'pending' }] }),
      ]
      for (const doc of others) expect(grantStep(doc, missing, true)).toBe(null)
    })

    it('derives the badge and the dialog view from the same step, so they agree', () => {
      const readings = [
        grants(),
        grants({ accessibility: 'missing' }),
        grants({ screen_recording: 'missing' }),
        grants({ accessibility: 'missing', screen_recording: 'missing' }),
        grants({ accessibility: 'unknown', screen_recording: 'unsupported' }),
        grants({ may_record: false }),
        grants({ may_record: false, screen_recording: 'missing' }),
      ]
      const docs = [atCheck, failedCheck, ready, ...SETUP_STATES.map(state => setupDoc(state, MAC)), ...SETUP_STATES.map(state => setupDoc(state))]
      for (const doc of docs) {
        for (const permissions of readings) {
          const asks = ['needs_permission', 'needs_restart'].includes(readinessFor(doc, permissions))
          expect(viewFor(doc, permissions) === 'permission').toBe(asks)
          expect(asks).toBe(grantStep(doc, permissions) !== null)
        }
      }
      expect(readinessFor(atCheck, grants({ accessibility: 'missing' }))).toBe('needs_permission')
      expect(viewFor(atCheck, grants())).toBe('verify')
      expect(viewFor(atCheck, grants(), true)).toBe('permission')
      // The restart step is the dialog's: the badge still says setup is not done.
      expect(readinessFor(atCheck, grants())).toBe('needs_setup')
    })

    it('polls the grants at the card poll cadence, inside the same bound, while a grant is missing', () => {
      const t0 = 1_000_000
      const cfg = { platform: 'macos', supported: true, permissions: grants({ accessibility: 'missing' }) } as Pick<
        ComputerUseConfigData,
        'platform' | 'supported' | 'permissions'
      >
      // One cadence, so the dialog's read and the card's land together and spawn one probe.
      expect(grantPollInterval('accessibility', t0, t0)).toBe(GRANT_POLL_MS)
      expect(GRANT_POLL_MS).toBe(permissionPollInterval(cfg, t0, t0))
      expect(permissionPollInterval(cfg, t0, t0 + GRANT_POLL_MAX_MS - 1)).toBe(GRANT_POLL_MS)
      expect(permissionPollInterval(cfg, t0, t0 + GRANT_POLL_MAX_MS)).toBe(false)
      expect(grantPollInterval('screen_recording', t0, t0 + GRANT_POLL_MAX_MS - 1)).toBe(GRANT_POLL_MS)
      expect(grantPollInterval('screen_recording', t0, t0 + GRANT_POLL_MAX_MS)).toBe(false)
      // Nothing to wait for: no step, or the restart, which only the person can do.
      expect(grantPollInterval(null, t0, t0)).toBe(false)
      expect(grantPollInterval('restart', t0, t0)).toBe(false)
    })
  })

  describe('the Screen Recording watch behind the restart step', () => {
    const missing = grants({ screen_recording: 'missing' })

    it('reads missing and then granted under one gateway as a restart', () => {
      const watch = watchScreenRecording(openScreenRecordingWatch(1000), 1000, missing, 10)
      expect(watch.sawMissing).toBe(true)
      expect(sawScreenRecordingTurnOn(watch, grants())).toBe(true)
      expect(sawScreenRecordingTurnOn(watch, missing)).toBe(false)
      expect(sawScreenRecordingTurnOn(watch, grants({ screen_recording: 'unknown' }))).toBe(false)
      // Granted from the start is nothing to restart for.
      expect(sawScreenRecordingTurnOn(watchScreenRecording(openScreenRecordingWatch(1000), 1000, grants(), 10), grants())).toBe(false)
    })

    it('ends the wait at a new gateway start, and no reading from before it starts it again', () => {
      const before = watchScreenRecording(openScreenRecordingWatch(1000), 1000, missing, 10)
      const after = watchScreenRecording(before, 2000, missing, 10)
      expect(after).toEqual({ gatewayStart: 2000, readSince: 10, sawMissing: false })
      // The cached reading, on every later render and handed out again with its own time.
      expect(watchScreenRecording(after, 2000, missing, 10)).toBe(after)
      expect(watchScreenRecording(after, 2000, missing, 4)).toBe(after)
      expect(sawScreenRecordingTurnOn(watchScreenRecording(after, 2000, grants(), 20), grants())).toBe(false)
      // A reading that arrived after it is the new gateway's.
      const fresh = watchScreenRecording(after, 2000, missing, 11)
      expect(fresh.sawMissing).toBe(true)
      expect(sawScreenRecordingTurnOn(fresh, grants())).toBe(true)
    })

    it('takes the first start it learns of as the gateway already running', () => {
      const watch = watchScreenRecording(openScreenRecordingWatch(undefined), undefined, missing, 10)
      expect(watchScreenRecording(watch, 1000, grants(), 20)).toEqual({ gatewayStart: 1000, readSince: Number.NEGATIVE_INFINITY, sawMissing: true })
    })

    it('returns the same watch when nothing changed, so a render can store it without looping', () => {
      const watch = openScreenRecordingWatch(1000)
      expect(watchScreenRecording(watch, 1000, grants(), 10)).toBe(watch)
      expect(watchScreenRecording(watch, undefined, undefined, 0)).toBe(watch)
      const armed = watchScreenRecording(watch, 1000, missing, 10)
      expect(watchScreenRecording(armed, 1000, missing, 20)).toBe(armed)
      expect(watchScreenRecording(armed, 1000, grants(), 30)).toBe(armed)
    })
  })

  describe('the desktop app asking macOS', () => {
    type Win = { gatewayRestartAPI?: { available?: () => Promise<unknown>; restart?: () => Promise<unknown> } }
    const win = window as unknown as Win
    afterEach(() => {
      delete win.gatewayRestartAPI
    })

    it('asks macOS from this window only on a gateway the desktop app started', async () => {
      type Grant = { computerUseGrantAPI?: { ask: (grant: string) => Promise<unknown> } }
      const grantWin = window as unknown as Grant
      try {
        // A plain browser: no ask, whatever the gateway.
        win.gatewayRestartAPI = { available: async () => true }
        expect(await canAskForGrant()).toBe(false)
        grantWin.computerUseGrantAPI = { ask: async () => 'asked' }
        expect(await canAskForGrant()).toBe(true)
        // A gateway started from a terminal and adopted by the app, a shell
        // without the call, a refusal, and any answer but `true`.
        delete win.gatewayRestartAPI
        expect(await canAskForGrant()).toBe(false)
        win.gatewayRestartAPI = {}
        expect(await canAskForGrant()).toBe(false)
        for (const answer of [false, 'true', 1, undefined]) {
          win.gatewayRestartAPI = { available: async () => answer }
          expect(await canAskForGrant()).toBe(false)
        }
        win.gatewayRestartAPI = {
          available: async () => {
            throw new Error('refused')
          },
        }
        expect(await canAskForGrant()).toBe(false)
      } finally {
        delete grantWin.computerUseGrantAPI
      }
    })
  })
})
