/**
 * The one ruling for what each face of the desktop agent's panel says and
 * holds (`faceRuling.ts`), over every cell of a generated table: face by run
 * by voice by kept words by card by words in the field. Each cell keeps the
 * promises the ruling makes, the faces draw the buttons it names, and the
 * controls main's panel showed in a cell that this one does not are the pinned
 * list below, each with the other way to it.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render } from '@testing-library/react'
import { i18nT } from '../../i18n/t'
import { FieldRow } from './DesktopAgentFieldRow'
import { IslandHead, Mark } from './DesktopAgentOrb'
import { PauseControl, StopButton } from './DesktopAgentSlot'
import { KeptRow, VoiceBar } from './DesktopAgentVoiceRow'
import { faceRuling, type FaceName, type FaceRow, type FaceState } from './faceRuling'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import type { IslandEnding, IslandViewState } from './useIslandView'

afterEach(cleanup)

const FACES = ['orb', 'pill', 'mark', 'opened', 'card'] as const
const RUNS = ['none', 'sending', 'sending again', 'running', 'just stepped', 'paused', 'stopping', 'stopping paused', 'done', 'stopped', 'not done'] as const
const VOICES = ['off', 'listening', 'reading', 'reading in a session', 'failed'] as const
const CARDS = ['none', 'approval', 'question', 'permission'] as const
type Run = (typeof RUNS)[number]
type Voice = (typeof VOICES)[number]
interface Cell { face: FaceName; run: Run; voice: Voice; kept: boolean; card: (typeof CARDS)[number]; words: boolean }

const LIVE: ReadonlySet<Run> = new Set(['sending', 'sending again', 'running', 'just stepped', 'paused', 'stopping', 'stopping paused'])
const ENDED: ReadonlySet<Run> = new Set(['done', 'stopped', 'not done'])
const mic = (c: Cell) => c.voice === 'listening' || c.voice === 'reading in a session'
const reading = (c: Cell) => c.voice === 'reading' || c.voice === 'reading in a session'

/** Whether the panel can be in *c* at all: `DesktopAgentPage` and
 *  `useIslandView` pick the face from the same state. */
function reachable(c: Cell): boolean {
  // Words are kept by an open session alone, whose microphone is on.
  if (c.kept && !mic(c)) return false
  // An approval or a question is a face of its own, and no other face is.
  if ((c.card === 'approval' || c.card === 'question') !== (c.face === 'card')) return false
  switch (c.face) {
    // At rest nothing is on it, and a grant keeps the typing face open.
    case 'orb': return c.run === 'none' && c.voice === 'off' && c.card === 'none' && !c.words
    case 'pill': return !LIVE.has(c.run)
    case 'mark': return c.run !== 'none'
    case 'opened': return c.run !== 'none'
    case 'card': return true
  }
}

const TABLE: Cell[] = []
for (const face of FACES) for (const run of RUNS) for (const voice of VOICES) for (const kept of [false, true]) for (const card of CARDS) for (const words of [false, true]) {
  const cell = { face, run, voice, kept, card, words }
  if (reachable(cell)) TABLE.push(cell)
}
const name = (c: Cell) => [c.face, c.run, c.voice, c.kept && 'kept', c.card !== 'none' && c.card, c.words && 'words'].filter(Boolean).join(' / ')

const stateOf = (c: Cell): FaceState => ({
  face: c.face,
  live: LIVE.has(c.run),
  running: c.run === 'running' || c.run === 'just stepped' || c.run === 'stopping',
  paused: c.run === 'paused' || c.run === 'stopping paused',
  stopping: c.run === 'stopping' || c.run === 'stopping paused',
  sending: c.run === 'sending' || c.run === 'sending again',
  // `useIslandView` gives no caption for a step of the run before.
  caption: c.run === 'just stepped',
  revealed: false,
  still: false,
  over: ENDED.has(c.run),
  notDone: c.run === 'not done',
  sendsHeard: false,
  listening: mic(c),
  speaking: reading(c),
  kept: c.kept,
  failed: c.voice === 'failed' && !c.words,
  words: c.words,
})
const rowsOf = (c: Cell) => { const r = faceRuling(stateOf(c)); return [r.run, r.voice, r.field].filter((x): x is FaceRow => x !== null) }
const idsOf = (c: Cell) => rowsOf(c).flatMap(r => r.buttons)
/** Every control on the face: the ruling's, and what each row brings itself. */
type Control = ReturnType<typeof idsOf>[number] | 'take' | 'switch' | 'retry' | 'type' | 'hide'
function controlsOf(c: Cell): Control[] {
  const { field, voice, run, kept, hide } = faceRuling(stateOf(c))
  const own: Control[] = field?.line === 'failed' ? ['retry', 'type'] : field?.line === 'field' && !field.buttons.includes('voice-stop') ? ['switch'] : []
  return [...(run?.buttons ?? []), ...(voice?.buttons ?? []), ...(kept ? ['take' as const] : []), ...(field?.buttons ?? []), ...own, ...(hide ? ['hide' as const] : [])]
}
/** The controls that show no word. A run's Stop is never one of them. */
const wordless = (c: Cell): ReadonlySet<Control> => new Set<Control>(['orb', 'send', 'pause', 'switch', 'hide', ...(c.face === 'opened' ? ['resume' as const] : [])])

/** The buttons in the row of the one that hides the panel, the orb and what the row brings itself counted;
 *  -1 on a face without it. */
function besideHide(c: Cell): number {
  const { run, field, hide } = faceRuling(stateOf(c))
  if (!hide) return -1
  const own = run ? 0 : field?.line === 'failed' ? 2 : field?.line === 'field' && !field.buttons.includes('voice-stop') ? 1 : 0
  return (run ?? field)!.buttons.length + own
}

describe('faceRuling: the button that hides the panel, face by face', () => {
  it('these faces have it, with so many buttons in its row', () => {
    const seen: Record<string, number[]> = {}
    for (const c of TABLE) {
      const n = besideHide(c)
      if (n < 0) continue
      const key = `${c.face}: ${(c.face === 'mark' ? 'not done' : faceRuling(stateOf(c)).field?.line) ?? 'rest'}`
      seen[key] = [...new Set([...(seen[key] ?? []), n])].sort()
    }
    expect(seen).toEqual({
      'orb: rest': [1], 'pill: field': [1, 2], 'pill: heard': [2], 'pill: speaking': [2], 'pill: failed': [2], 'mark: not done': [1],
    })
  })
})

describe('faceRuling: every cell of the table', () => {
  it('covers every face, run, voice, card and kept words', () => {
    expect(TABLE).toHaveLength(981)
    for (const [key, all] of [['face', FACES], ['run', RUNS], ['voice', VOICES], ['card', CARDS]] as const) {
      expect(new Set(TABLE.map(c => c[key]))).toEqual(new Set(all))
    }
  })

  it.each(TABLE.map(c => [name(c), c] as const))('%s', (_name, c) => {
    const s = stateOf(c)
    const { run, voice, field, kept, hide } = faceRuling(s)
    const ids = idsOf(c)
    // Each button once on the whole face.
    expect(new Set(ids).size).toBe(ids.length)
    // A microphone that is on, or a reply read aloud, has a stop of its own.
    expect(ids.includes('voice-stop')).toBe(s.listening || s.speaking)
    // Kept words have a row of their own, and change no other row.
    expect(kept).toBe(s.kept)
    expect({ run, voice, field }).toEqual((({ run, voice, field }) => ({ run, voice, field }))(faceRuling({ ...s, kept: false })))
    // A live run has its Stop, and no other face shows one.
    expect(ids.includes('stop')).toBe(s.live)
    // The way to hide the panel: on each face that stays until the person
    // acts, never beside a live run or on a card.
    expect(hide).toBe(!s.live && (c.face === 'orb' || c.face === 'pill' || (c.face === 'mark' && c.run === 'not done')))
    // Two buttons in a row, or the three main had there; three at most with
    // the one that hides the panel, which ends the face's first row.
    const three = new Set<FaceRow | null>([c.face === 'opened' && s.live ? run : null, c.face === 'mark' && c.run === 'paused' ? run : null])
    for (const r of [run, voice, field]) {
      if (!r) continue
      expect(r.buttons.length).toBeLessThanOrEqual(three.has(r) ? 3 : 2)
      expect(r.buttons.length + (hide && r === (run ?? field) ? 1 : 0) + (r.line === 'field' && !r.buttons.includes('voice-stop') ? 1 : 0)).toBeLessThanOrEqual(3)
      // The bars say the microphone is on, so its stop is in the row.
      if (r.bars) expect(s.listening && r.buttons.includes('voice-stop')).toBe(true)
    }
    // One order for the words of a run's row, on every face that has one.
    if (c.face === 'mark') {
      const line = s.stopping ? 'stopping' : s.paused ? 'paused' : s.sending ? 'sending' : s.caption ? 'caption' : s.live ? 'none' : 'ending'
      expect(run?.line).toBe(line)
    }
  })
})

describe('faceRuling: words that go by themselves', () => {
  it('while a capture sent by the shortcut is written down, no face has the way to hide the panel', () => {
    for (const c of TABLE.filter(c => c.face !== 'orb')) expect(faceRuling({ ...stateOf(c), sendsHeard: true }).hide, name(c)).toBe(false)
  })
})

describe('faceRuling: the faces draw what it names', () => {
  const TEST_ID: Record<Control, string> = {
    orb: 'orb', stop: 'desktop-agent-stop', resume: 'desktop-agent-resume', pause: 'desktop-agent-pause', 'voice-stop': 'desktop-agent-stop-listening',
    take: 'desktop-agent-take-heard', send: 'desktop-agent-send', new: 'desktop-agent-new', switch: 'desktop-agent-mode', retry: 'desktop-agent-voice-retry', type: 'desktop-agent-type-instead', hide: 'desktop-agent-hide',
  }
  const nothing = () => {}
  const panelOf = (c: Cell) => {
    const s = stateOf(c)
    return {
      live: s.live, run: s.running ? 'running' : s.paused ? 'paused' : 'idle', stopping: s.stopping, sending: s.sending, sendingWords: s.sending ? 'open Mail' : '',
      listening: s.listening, speaking: s.speaking, text: s.words ? 'open Notes' : '', mode: 'voice', feed: { steps: s.over ? [{}] : [], reply: '' },
      handsFree: { open: s.listening, holding: s.kept, heard: s.kept ? 'did you see the game' : null, pulse: 0, level: 0, takeHeard: () => true },
      voice: { noteComposerValue: nothing, noteUserInput: nothing }, fieldRef: nothing, setText: nothing, submit: nothing, startInput: nothing, toggleMode: nothing,
      stop: nothing, stopReply: nothing, stopListening: nothing, pause: nothing, resume: nothing, startNew: nothing, closePanel: nothing,
    } as unknown as DesktopAgentPanel
  }
  const ENDING: Partial<Record<Run, IslandEnding>> = { done: 'done', stopped: 'stopped', 'not done': 'not-done' }
  const viewOf = (c: Cell) => ({ caption: stateOf(c).caption ? 'Click in Notes' : '', ending: ENDING[c.run] ?? null, fading: false, inView: true, see: nothing, hold: nothing, expand: nothing, collapse: nothing }) as unknown as IslandViewState

  function draw(c: Cell) {
    const s = stateOf(c)
    const panel = panelOf(c)
    const { run, voice, kept } = faceRuling(s)
    switch (c.face) {
      case 'mark':
        return <Mark panel={panel} view={viewOf(c)} slot="none" status="Working" step="" stopping={s.stopping} still={false} press={{ onPointerDown: nothing }} />
      case 'opened':
        return <><IslandHead panel={panel} view={viewOf(c)} slot="none" status="Working" step="" stopping={s.stopping} control={<PauseControl panel={panel} />} /><FieldRow panel={panel} foot /></>
      case 'card':
        return <>{run?.buttons.includes('stop') && <StopButton panel={panel} />}{voice && <VoiceBar panel={panel} row={voice} />}{kept && <KeptRow panel={panel} />}</>
      default:
        return <><FieldRow panel={panel} failed={s.failed} />{kept && <KeptRow panel={panel} />}</>
    }
  }

  // The orb at rest is one button, and the orb of the request's row is the
  // page's to draw, as is where a card's Stop stands (`DesktopAgentPage.*.test.tsx`).
  const drawn = TABLE.filter(c => c.face !== 'orb' && c.card !== 'permission')
  it.each(drawn.map(c => [name(c), c] as const))('%s', (_name, c) => {
    const { container } = render(draw(c))
    const got = [...container.querySelectorAll('button')].map(b => b.dataset.testid === 'desktop-agent-mark' || b.dataset.testid === 'desktop-agent-collapse' ? 'orb' : b.dataset.testid)
    const pages = c.face === 'pill' ? ['orb'] : []
    expect(got.sort()).toEqual(controlsOf(c).filter(id => !pages.includes(id)).map(id => TEST_ID[id]).sort())
    // Not sent stands beside each Send of kept words.
    expect(container.textContent?.includes(i18nT('desktopAgent.panel.not_sent')) ?? false).toBe(c.kept)
    // Each button says its word, but for the icons.
    for (const id of controlsOf(c)) {
      const button = pages.includes(id) || id === 'orb' ? null : container.querySelector(`[data-testid="${TEST_ID[id]}"]`)
      if (button) expect(button.textContent !== '', id).toBe(!wordless(c).has(id))
    }
    // While a run is live its Stop says its word, a second stop beside it or
    // not, and comes before that one.
    const stop = container.querySelector(`[data-testid="${TEST_ID.stop}"]`)
    expect(stop !== null).toBe(stateOf(c).live)
    if (stop) {
      expect(stop).toHaveTextContent(i18nT('desktopAgent.panel.stop'))
      const other = container.querySelector(`[data-testid="${TEST_ID['voice-stop']}"]`)
      if (other) expect(stop.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    }
    // No group of buttons on the screen has more than two beside a send in the field, but for the rows
    // that had three on main, and the way to hide the panel is a group of its own.
    if (besideHide(c) >= 2) expect(container.querySelector('[data-testid="desktop-agent-hide"]')?.closest('[data-desktop-agent-group="panel"]')).toHaveClass('border-l')
    // No row on the screen has more than three.
    for (const row of container.querySelectorAll('.h-9')) expect(row.querySelectorAll('button').length).toBeLessThanOrEqual(3)
    // No button without a name, its word on screen or not.
    for (const b of container.querySelectorAll('button')) expect(b.getAttribute('aria-label') || b.textContent).toBeTruthy()
  })
})

describe('faceRuling: what main\'s panel showed in the same state', () => {
  type Main = Control | 'field'
  /** Main's controls: the input pill, the run's mark, and the island, which
   *  held a card too, over its field row. */
  function mainOf(c: Cell): Main[] {
    const s = stateOf(c)
    const row: Main[] = ['field', ...(s.words && !(c.face === 'pill' && s.kept) ? ['send' as const] : []), s.listening ? 'voice-stop' : 'switch']
    if (c.face === 'orb' || c.face === 'pill') return [...row, ...(s.kept ? ['take' as const] : []), ...(s.over ? ['new' as const] : [])]
    const run: Main[] = [s.kept ? 'take' : 'orb', ...(s.live ? ['stop' as const] : []), ...(s.live && s.paused ? ['resume' as const] : [])]
    if (c.face === 'mark') return run
    return [...run, ...(s.live && s.running ? ['pause' as const] : []), ...(s.over ? ['new' as const] : []), ...row]
  }
  /** The field is on the request's row whatever its words say: off the screen
   *  where other words stand in its place, it still takes what is typed. */
  const hereOf = (c: Cell): Main[] => [...controlsOf(c), ...(faceRuling(stateOf(c)).field ? ['field' as const] : [])]

  /** Cells, by face and control. A card's face is its card, the run's Stop and
   *  the voice's row: the rest waits for the answer, or for the chat, which
   *  has all of it. While the voice's stop is in a run's row a press on the
   *  face or the Down Arrow opens the run. A Stop on its way takes Pause and
   *  Resume. Command+D is the switch wherever a stop of the voice has its
   *  place, Enter sends the words heard, and New is back once listening ends,
   *  with the empty field, or on the opened run. The orb at rest is a press from the field. */
  const LOST: Record<string, number> = {
    'card: field': 308, 'card: new': 84, 'card: orb': 220, 'card: pause': 84, 'card: resume': 56, 'card: send': 154, 'card: switch': 132,
    'mark: orb': 72, 'mark: resume': 28,
    'opened: pause': 28, 'opened: resume': 28, 'opened: switch': 40,
    'orb: field': 1, 'orb: switch': 1,
    'pill: new': 72, 'pill: send': 16, 'pill: switch': 24,
  }

  it('every control main showed that a cell here does not is one of these, each with its other way', () => {
    const lost: Record<string, number> = {}
    for (const c of TABLE) for (const id of mainOf(c)) {
      if (!hereOf(c).includes(id)) lost[`${c.face}: ${id}`] = (lost[`${c.face}: ${id}`] ?? 0) + 1
    }
    expect(lost).toEqual(LOST)
  })

  it('no stop, no Send for kept words and no stop of the voice is among them', () => {
    for (const c of TABLE) {
      for (const id of ['stop', 'voice-stop', 'take'] as const) if (mainOf(c).includes(id)) expect(controlsOf(c), `${name(c)}: ${id}`).toContain(id)
    }
  })
})
