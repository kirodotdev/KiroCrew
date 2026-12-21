/**
 * Isolated capture entry for a Bot chat's live caption while the Bot works.
 *
 * WHY ISOLATED: the caption only exists inside a running Bot turn, which needs
 * the app shell, a live websocket and a seeded member slot. The component
 * itself is not mocked: the real CrewmateLiveActivity renders against the real
 * stylesheet, fed the readings `useSlotActivity` would hand it, on the timeline
 * a turn produces them.
 *
 * Scene + theme come from the query string: ?scene=stream&theme=dark
 *   stream   a call runs and returns, then its reasoning streams in, a word
 *            every 120 ms from 1.5 s
 *   burst    two calls that each return in 200 ms: the first step keeps the
 *            line for its full hold although the second starts at 400 ms
 *   no-step  reasoning before any step of the turn
 *   long     a call with a long title, then a long reasoning phase: three
 *            paragraphs stream in over about 25 s, a word every 250 ms, with a
 *            pause between them, so a long done step, Thinking… with its count
 *            and a long thought share the caption's one row, truncated
 *
 * ?reasoning=off draws what Settings → Chat → Show Thinking Inline off (the
 * default) draws: the host then hands the caption no reasoning text.
 */
import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'

// Initialise i18next exactly as main.tsx does, or every label renders blank.
import { initI18n } from '../src/i18n/all'
import CrewmateLiveActivity from '../src/components/chat/CrewmateLiveActivity'
import { thoughtLine } from '../src/components/chat/liveThought'
import type { PillActivity } from '../src/pages/members/pillActivity'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const scene = params.get('scene') || 'stream'
const theme = params.get('theme') || 'dark'
const reasoningShown = params.get('reasoning') !== 'off'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const step = (title: string): PillActivity => ({ kind: 'tool', text: title, fullText: title })
const thinking: PillActivity = { kind: 'thinking', text: 'Thinking…' }
const TRACE =
  'The release notes name two regions for the new setting.\n\n'
  + 'Now I need to check whether the second region is live before I answer, so I will read its status page next.'

/** One reading at a time offset (ms), with the reasoning so far when it changes. */
type Beat = [number, PillActivity, string?]

/** *text* arriving a word at a time from *start*, every *every* ms. */
const streamed = (text: string, start: number, every: number): Beat[] => {
  const parts = text.match(/\S+\s*/g) ?? []
  return parts.map((_, i): Beat => [start + i * every, thinking, parts.slice(0, i + 1).join('')])
}

const words = TRACE.match(/\S+\s*/g) ?? []
const LONG = [
  'The build log shows the integration tests passed, but the deploy step never started, so the pipeline is waiting on something before it promotes.',
  'The approval stage looks like the blocker: it needs a person to approve it, and nobody has yet. I should find out who owns that approval before I ask anyone.',
  'The owners file names the release team. I will read their on-call schedule next, then draft a short message asking for the approval with the build link.',
]
const longTrace = (n: number) => LONG.slice(0, n).join('\n\n') + (n < LONG.length ? '\n\n' : '')
const SCENES: Record<string, Beat[]> = {
  stream: [
    [0, step('Read the release notes for the config change')],
    [300, thinking],
    ...words.map((_, i): Beat => [1500 + i * 120, thinking, words.slice(0, i + 1).join('')]),
  ],
  // Readings 200 ms apart, so a loaded page cannot fold two into one render.
  burst: [
    [0, step('Read the release notes for the config change')],
    [200, thinking],
    [400, step('List the regions the config names')],
    [600, thinking],
  ],
  'no-step': [[0, thinking, TRACE]],
  long: [
    [0, step('Read the deploy pipeline’s build log and the integration test report for this release')],
    [300, thinking],
    ...streamed(LONG[0], 1200, 250),
    ...streamed(LONG[1], 9000, 250).map(([at, a, text]): Beat => [at, a, longTrace(1) + text]),
    ...streamed(LONG[2], 17500, 250).map(([at, a, text]): Beat => [at, a, longTrace(2) + text]),
  ],
}

function Turn() {
  const beats = Object.hasOwn(SCENES, scene) ? SCENES[scene] : SCENES.stream
  const [activity, setActivity] = useState<PillActivity>(beats[0][1])
  const [trace, setTrace] = useState(beats[0][2] ?? '')
  useEffect(() => {
    const ids = beats.slice(1).map(([at, reading, text]) => setTimeout(() => {
      setActivity(reading)
      if (text !== undefined) setTrace(text)
    }, at))
    return () => ids.forEach(clearTimeout)
  }, [beats])
  return <CrewmateLiveActivity activity={activity} thought={reasoningShown ? thoughtLine(trace) : ''} reasoning={reasoningShown} />
}

initI18n()

createRoot(document.getElementById('root')!).render(
  <div style={{ background: 'var(--bg)', padding: 24, minHeight: '100vh', width: 720, fontFamily: 'var(--font-ui, system-ui)' }}>
    <Turn />
  </div>,
)
