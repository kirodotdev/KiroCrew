/**
 * What the panel makes of an open conversation with a voice that talks by itself: the icon's look,
 * the state word, whose cards show, and what a screen reader is told and when.
 */
import { useEffect, useRef } from 'react'
import { useAppDispatch, useAppSelector } from '../../store'
import { pendingQuestionFor, selectSlotPendingApproval, warmSlotCache } from '../../store/chatSlice'
import type { LiveTalk, LiveTask } from '../../lib/liveConversation'
import type { GhostMood } from './desktopAgentIsland'
import type { OrbRing } from './orbRuling'

export interface TalkLook {
  ghost: GhostMood
  ring: OrbRing
  /** The state word's catalog key, or null for the panel's own: a run of its own says what it does. */
  status: string | null
}

/** The microphone is on already, and its mark with it: what is said now is answered later. */
const CONNECTING: TalkLook = { ghost: 'listening', ring: 'working', status: 'pages.settings.instancesPanel.state_connecting' }

export const waitsForOk = (task: LiveTask) => task.state === 'permission'

/** What a step of the voice did not press, whoever speaks: the voice can say that it did. */
export const LEFT = 'desktopAgent.talk.left'
/** A wish that the person paused half-way, also when the voice said that it is done. */
export const PAUSED = 'desktopAgent.talk.paused'

/** The look of *talk*, or null for the panel's own: with nobody speaking and no task that waits or
 *  works. A voice, the person's or its own, goes before what goes on beside it. While it still
 *  connects, which can take a sign-in, the ring is that of work. */
export function talkLook(talk: LiveTalk | null, hearing: boolean, live: boolean, connecting = false): TalkLook | null {
  const look = talk && (connecting ? CONNECTING : lookOf(talk, hearing))
  return look && live && look.status !== LEFT ? { ...look, status: null } : look
}

function lookOf(talk: LiveTalk, hearing: boolean): TalkLook | null {
  const left = talk.left ? LEFT : talk.paused && PAUSED
  if (talk.speaking) return { ghost: 'speaking', ring: 'speaking', status: left || 'desktopAgent.talk.talking' }
  if (hearing) return { ghost: 'listening', ring: 'hearing', status: left || 'desktopAgent.panel.status_listening' }
  if (talk.tasks.some(waitsForOk)) return { ghost: 'waiting', ring: 'attention', status: 'desktopAgent.panel.card_needs_ok' }
  if (left === PAUSED) return { ghost: 'paused', ring: 'paused', status: left }
  if (left) return { ghost: 'waiting', ring: 'attention', status: left }
  if (talk.tasks.some(task => task.state === 'running' || task.state === 'job')) return { ghost: 'working', ring: 'working', status: 'desktopAgent.panel.status_working' }
  return null
}

/** The chat whose card the panel shows: its own while that has one it still shows (*slot*, until its
 *  cards *ended*), else that of the first task of *talk* whose card this window has. Of a task's
 *  questions only the OK of a browser step is one: it has choices only, and the voice cannot answer
 *  it. A task's chat is read once as it begins to wait. */
export function useCardSlot(slot: string | null, ended: boolean, talk: LiveTalk | null): string | null {
  const dispatch = useAppDispatch()
  const waiting = (talk?.tasks ?? []).filter(task => waitsForOk(task) && task.slot !== slot).map(task => task.slot)
  const asked = waiting.join('\n')
  useEffect(() => {
    if (asked) for (const chat of asked.split('\n')) void dispatch(warmSlotCache(chat))
  }, [asked, dispatch])
  return useAppSelector(s => {
    const question = (chat: string) => pendingQuestionFor(s.chat.pendingQuestions, chat)
    if (slot && !ended && (selectSlotPendingApproval(s, slot) || question(slot))) return slot
    return waiting.find(chat => selectSlotPendingApproval(s, chat) || question(chat)?.questions.some(q => q.choicesOnly)) ?? slot
  })
}

/** *value*, or what it was before the voice began to speak while it does: what a screen reader
 *  says must not go over the voice, and a state that is back by then is not said again. */
export function useSaidAfterVoice<T>(value: T, voice: boolean): T {
  const last = useRef(value)
  if (!voice) last.current = value
  return last.current
}
