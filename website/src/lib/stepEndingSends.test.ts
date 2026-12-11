import { afterEach, describe, expect, it, vi } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'

import { browserLiveStore } from '../hooks/useBrowserLive'
import { captureBrowserStepsAtSend } from './resolveAskAfterSend'
import { ENDS_WAITING_STEPS, type ChatSend } from './stepEndingSends'

/**
 * The one table of which chat sends end a browser step waiting on that chat's
 * live view (`stepEndingSends`), and the source scan that keeps every send in it.
 *
 * A dashboard file that sends a chat message (`sendTurn(`, `api.sendChat(`, or the
 * composer's `send(` with a kind) is a row of `SENDS`, naming the sends it makes.
 * A new sending file without a row fails here, and so does a file whose sends
 * end no step but that still reads or releases the waiting steps.
 */

const EXPECTED: Record<ChatSend, boolean> = {
  composer: true,
  composer_steer: true,
  card_start: true,
  app_text: false,
  armed_auto_send: false,
  pane_send: true,
  pane_steer: true,
  pane_card_answer: true,
  needs_me_reply: true,
  broadcast: false,
  attention_card_answer: false,
  worker_question_answer: false,
  member_document_comments: false,
  member_goal_message: false,
  dashboard_card_reply: false,
  artifact_companion: false,
  request_feature: false,
  app_sdk: false,
  app_seed: false,
  browser_handback_note: false,
  side_question: false,
  sign_in_sentence: false,
}

/** Every dashboard file that sends into a chat, and the sends it makes. */
const SENDS: Record<string, readonly ChatSend[]> = {
  'pages/chat/page/composerSend.ts': ['composer', 'card_start', 'app_text', 'armed_auto_send'],
  'pages/chat/page/launchIntake.ts': ['armed_auto_send', 'app_text'],
  'pages/chat/page/busyTurnControls.ts': ['composer_steer'],
  'pages/chat/page/turnActions.ts': ['composer_steer'],
  'components/useChatPaneSend.ts': ['pane_send', 'pane_steer', 'pane_card_answer'],
  'pages/chat-sidebar/NeedsMeHoverCard.tsx': ['needs_me_reply'],
  'pages/chat-sidebar/BroadcastPanel.tsx': ['broadcast'],
  'pages/chat/command-center/AttentionCard.tsx': ['attention_card_answer'],
  'components/crew/MateWorkerQuestions.tsx': ['worker_question_answer'],
  'hooks/useMemberDocumentComments.ts': ['member_document_comments'],
  'pages/members/MembersPageProfile.tsx': ['member_goal_message'],
  'pages/members/sendCardReply.ts': ['dashboard_card_reply'],
  'pages/useArtifactDetailPageCompanion.ts': ['artifact_companion'],
  'shell/topbar/requestFeature.ts': ['request_feature'],
  'app-sdk/ChatEmbed.tsx': ['app_sdk'],
  'app-sdk/hostSessions.ts': ['app_sdk'],
  'app-sdk/useChatSession.ts': ['app_seed'],
  'apps/auto-improvement/lib/agentSession.ts': ['app_seed'],
  'hooks/useBrowserLive.ts': ['browser_handback_note'],
  'pages/chat/ChatInput.tsx': ['side_question'],
  'pages/chat/SideChat.tsx': ['side_question'],
  'pages/chat/ChatHeaderMenu.tsx': ['sign_in_sentence'],
}
/** Files that reach a chat only through the composer's `send(`, not `sendTurn(` itself. */
const COMPOSER_CALLERS = new Set(['pages/chat/page/launchIntake.ts', 'pages/chat/page/busyTurnControls.ts'])
/** The transport's own definition and its receipt helper: not a send of their own. */
const TRANSPORT = new Set(['chat-core/transport/sendTurn.ts', 'chat-core/transport/steerReceipt.ts'])

const SRC = join(__dirname, '..')
const SENDING = /\bsendTurn\(|\bapi\.sendChat\(/

function sources(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) {
      if (name !== 'node_modules' && name !== 'test' && name !== '__tests__') sources(path, out)
    } else if (/\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) && !name.endsWith('.d.ts')) {
      out.push(relative(SRC, path).split('\\').join('/'))
    }
  }
  return out
}
const text = (file: string) => readFileSync(join(SRC, file), 'latin1')

describe('the table of sends that end a waiting browser step', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('gives every send its pinned answer', () => {
    expect(ENDS_WAITING_STEPS).toEqual(EXPECTED)
  })

  it('names every dashboard file that sends into a chat', () => {
    const sending = sources(SRC).filter(f => !TRANSPORT.has(f) && SENDING.test(text(f))).sort()
    const listed = Object.keys(SENDS).filter(f => !COMPOSER_CALLERS.has(f)).sort()
    expect(sending).toEqual(listed)
    for (const f of COMPOSER_CALLERS) expect(text(f), f).toMatch(/\bsend\(/)
  })

  it('has a row for every send the table names', () => {
    const used = new Set(Object.values(SENDS).flat())
    expect(Object.keys(EXPECTED).filter(k => !used.has(k as ChatSend))).toEqual([])
  })

  it('reads the waiting steps only where a send ends them, by its own name', () => {
    for (const [file, sends] of Object.entries(SENDS)) {
      const src = text(file)
      const ends = sends.some(s => EXPECTED[s])
      const touches = /captureBrowserStepsAtSend\(|releaseBrowserStepsAfterSend\(/.test(src)
      expect(touches, `${file} ${ends ? 'ends steps and must read them' : 'ends no step and must not read them'}`).toBe(ends)
      for (const m of src.matchAll(/captureBrowserStepsAtSend\([^,)]+,\s*'([a-z_]+)'\)/g)) {
        expect(sends, `${file} passes '${m[1]}'`).toContain(m[1])
      }
      // A send that ends steps names itself in its file, so dropping its read fails here.
      for (const s of sends.filter(k => EXPECTED[k] && file !== 'pages/chat/page/turnActions.ts')) {
        expect(src, `${file} reads the steps for '${s}'`).toContain(`'${s}'`)
      }
    }
  })

  it('marks every armed auto-send as one, so it ends no step', () => {
    const calls = [...text('pages/chat/page/launchIntake.ts').matchAll(/\bsend\(txt,[^\n]*\)/g)].map(m => m[0])
    expect(calls).toHaveLength(2)
    for (const call of calls) expect(call, call).toMatch(/, true\)$/)
  })

  it('reads no step for a send that ends none', () => {
    vi.spyOn(browserLiveStore, 'stepsUpto').mockReturnValue(5)
    for (const send of Object.keys(EXPECTED) as ChatSend[]) {
      expect(captureBrowserStepsAtSend('chat-1', send), send).toBe(EXPECTED[send] ? 5 : 0)
    }
  })
})
