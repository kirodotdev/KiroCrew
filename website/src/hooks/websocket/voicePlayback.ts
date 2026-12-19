/** Streaming playback of the on-screen slot's spoken reply (`storeFocusedSlot`:
 *  a mounted crewmate thread, else the active chat).
 *
 *  Owns the synthesis request chain, the PCM player and the media-element
 *  queue, the per-message speech progress, the auto-speak preference, and the
 *  interruption rules; the socket routes the `voice_*` frames and the
 *  transcript's stream and turn boundaries here. */
import { useMemo, useRef } from 'react'
import { store, type AppDispatch } from '../../store'
import { setVoicePlaying, setVoicePreparing, setVoicePaused, setVoiceAudio, selectSlotMessages } from '../../store/chatSlice'
import { api } from '../../api/client'
import { VoicePcmPlayer, voiceBoundary, createVoiceRequestId, splitForSynthesis } from '../../lib/voicePlayback'
import { reportVoiceFailure } from '../../lib/voiceFailure'
import { voiceSpeedMultiplier } from '../../lib/voiceSpeed'
import { speakOnClient, stopClientSpeech, pauseClientSpeech, resumeClientSpeech, clientSpeechAvailable } from '../../lib/clientSpeech'
import { opensTurn } from '../../pages/chat/RecoveryCard'
import type { ChatMessage } from '../../types'
import type { FrameData } from './frames'
import { storeFocusedSlot } from '../../lib/storeFocusedSlot'
import { getMountedMemberThreadSlot } from '../../lib/mountedMemberThread'
import { isCrewmateSpeech } from '../../components/chat/crewmateBubbles'
import { isHiddenReplyAt } from '../../app-sdk/turnPolicyBlock'
import { wasDictatedSend } from '../../chat-core/composer/dictationProvenance'
import { rowSendIds } from '../../utils/rowSendIds'
import { setVoiceSpeakMode, type VoiceSpeakMode } from '../../lib/voiceSpeakMode'
import { isSystemNoticeKind, noticeKindOf } from '../../lib/systemNotice'

type VoiceProgress = {
  slot: string
  messageId: string
  spokenLen: number
}

/** One synthesis request of the current playback context, kept so Restart can
 *  speak the context again from its first sentence. `clientFallback` marks a
 *  manual Read aloud that may be spoken on the client when the gateway cannot
 *  synthesize. */
type VoiceRequest = {
  slot: string
  text: string
  request_id: string
  clientFallback: boolean
}

type LastTurnReply = (m: ChatMessage, index: number, messages: readonly ChatMessage[]) => boolean

/** The newest reply of the turn that just ended, or null when that turn
 *  produced none (it failed before any reply text). `isReply` says which rows
 *  count as the reply; the default is a Sessions-chat assistant row that is
 *  actually drawn, while a crewmate thread passes `isCrewmateSpeech`, so a
 *  status row it hides (a compaction notice) is never read aloud. The walk
 *  stops at the turn's opener (`opensTurn`) over the unfiltered rows, so an
 *  earlier turn's reply is never read aloud again for a turn that said nothing. */
export function replyOfLastTurn(
  msgs: readonly ChatMessage[],
  isReply?: LastTurnReply,
): ChatMessage | null {
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    const reply = isReply ? isReply(m, i, msgs) : m.role === 'assistant' && !isHiddenReplyAt(m, msgs, i)
    if (reply) return m
    if (opensTurn(m)) return null
  }
  return null
}

/** Whether the newest turn holds a message this tab sent from dictation: its
 *  opener (every send a merged queue row stands for) or a steer into it. Walks
 *  back to the opener like `replyOfLastTurn`, so an earlier turn's dictation
 *  never counts. A steer of any role stays inside the running turn, and a
 *  crewmate send counts whether it opened its turn or was steered into one. A
 *  send still waiting is a `queued` row, which the walk passes; one parked
 *  behind the running turn with its row already written (`queuedEntryId`) is
 *  read as the newest turn's opener, so it decides the rest of the running
 *  reply as well as its own: the live tab sees no turn end between the two. */
export function turnWasDictated(msgs: readonly ChatMessage[]): boolean {
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    if (m.role === 'user' && rowSendIds(m.meta).some(wasDictatedSend)) return true
    if (!m.meta?.steer && opensTurn(m)) return false
  }
  return false
}

/** Every reply row of the turn that just ended, oldest first: the segment rows
 *  a tool call closed (`finalizeTrailingStreaming`) plus the trailing streaming
 *  row. The summary mode speaks one summary of all of them, because a turn
 *  that says "the migration failed" before its tool call and "Done." after it
 *  must not be summarized from "Done." alone. Same walk as `replyOfLastTurn`. */
export function replyRowsOfLastTurn(
  msgs: readonly ChatMessage[],
  isReply?: LastTurnReply,
): ChatMessage[] {
  const rows: ChatMessage[] = []
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    const reply = isReply ? isReply(m, i, msgs) : m.role === 'assistant' && !isHiddenReplyAt(m, msgs, i)
    if (m.role === 'streaming' || reply) rows.push(m)
    else if (opensTurn(m)) break
  }
  return rows.reverse()
}

function voiceMessageId(message: ChatMessage): string {
  const clientId = message.meta?.clientTs
  if (typeof clientId === 'string' && clientId) return clientId
  if (message.ts) return message.ts
  const serverId = message.meta?.mid
  return typeof serverId === 'string' ? serverId : ''
}

export interface VoicePlayback {
  /** Audio frames have no reconnect replay: a lost socket ends the stream. */
  releaseVoiceOnSocketLoss(): void
  /** Re-read the auto-speak preference from the server. */
  refreshAutoSpeak(): void
  /** After a chunk flush landed text in the on-screen slot (`storeFocusedSlot`):
   *  speak the sentences it completed. */
  speakStreamedDelta(slot: string): void
  /** `chat_segment`: speak the rest of the streaming message. */
  speakSegmentTail(slot: string): void
  /** `chat_done`: speak the rest of the finished message. */
  speakTurnTail(slot: string): void
  /** `chat_done` while auto-speak is off or muted: the preference may have
   *  changed, so re-read it. */
  refreshAutoSpeakIfSilent(slot: string): void
  /** A new user turn or a new active slot starts a new playback context. */
  resetForNewTurn(): void
  onVoiceChunk(data: FrameData): void
  onVoiceComplete(data: FrameData): void
  onVoiceError(data: FrameData): void
  /** Listen for the page's voice events; returns the teardown. */
  attachWindowEvents(): () => void
  /** Unmount: stop playback and close the audio context. */
  dispose(): void
}

export function useVoicePlayback(dispatch: AppDispatch): VoicePlayback {
  const voiceQueueRef = useRef<string[]>([])
  const voicePlayingRef = useRef(false)
  const pcmPlayerRef = useRef<VoicePcmPlayer | null>(null)
  const voiceEpochRef = useRef(0)
  const voiceRequestsRef = useRef(new Map<string, string>())
  // Requests started by the manual Read aloud with a client-speech fallback
  // allowed. Keyed by request id, each entry pins the playback epoch at start
  // and the text to speak. The playback owner consults this to decide a
  // `voice_unavailable` outcome — speak on the client vs show the failure
  // notice — from whichever signal arrives first (the WS `voice_error` frame or
  // the HTTP failure), and a stale epoch (Stop / new turn bumped it) is rejected.
  const fallbackRef = useRef(new Map<string, { epoch: number; slot: string; text: string }>())
  // True while client-side fallback speech is the thing playing. It does NOT
  // depend on the socket, so a socket drop must not report it as a failure or
  // stop it — unlike gateway audio, which a lost socket genuinely ends.
  const clientSpeakingRef = useRef(false)
  // Active-slot requests that have not delivered audio yet, behind `voicePreparing`.
  const awaitingAudioRef = useRef(new Set<string>())
  const pendingVoiceRef = useRef<VoiceRequest | null>(null)
  const activeAudioRef = useRef<HTMLAudioElement | null>(null)
  const playAttemptRef = useRef(0)
  const autoSpeakRef = useRef(false)
  // `voice_reply.auto_speak_after_dictation`: auto-speak only a turn the user dictated.
  const afterDictationRef = useRef(false)
  const speechRateRef = useRef<string | undefined>(undefined)
  // `full` speaks sentences as they stream; `summary` waits for the finished
  // reply, asks the gateway for a spoken summary and speaks that (or the full
  // reply when no summary came back). Mirrored into `lib/voiceSpeakMode` for
  // the Read aloud menu action, which runs outside this hook.
  const speakModeRef = useRef<VoiceSpeakMode>('full')
  // Speech offsets belong to one concrete message. A segment for another slot
  // must not reset the active message, and a new post-tool segment must start
  // from zero even while the previous message remains in the transcript.
  const voiceProgressRef = useRef<VoiceProgress | null>(null)
  // Message ids the summary mode has already folded into a spoken summary, so
  // a repeated completion event for the same turn cannot summarize them twice.
  // Several rows share one turn, which the single-message progress record above
  // cannot hold. Cleared with the playback context on a new turn.
  const summarizedRef = useRef(new Set<string>())
  const voiceMutedRef = useRef(false)  // suppress incoming chunks after interrupt
  // The requests of the current playback context in the order they were
  // spoken, for Restart. A new context (Stop, a new turn, a new manual Read
  // aloud, a slot change) empties it through `stopVoice`.
  const spokenRef = useRef<VoiceRequest[]>([])
  const synthChainRef = useRef<Promise<unknown>>(Promise.resolve())  // serialize TTS calls

  return useMemo<VoicePlayback>(() => {
    const isVoicePaused = () => store.getState().chat.voicePaused

    const awaitAudio = (requestId: string) => {
      const wasPreparing = awaitingAudioRef.current.size > 0
      awaitingAudioRef.current.add(requestId)
      if (!wasPreparing) dispatch(setVoicePreparing(true))
    }
    const audioSettled = (requestId: string) => {
      if (awaitingAudioRef.current.delete(requestId) && awaitingAudioRef.current.size === 0) {
        dispatch(setVoicePreparing(false))
      }
    }

    // When the gateway reports it cannot synthesize at all (`voice_unavailable`,
    // or Polly rejecting the voice/engine/region as `voice_polly_rejected`)
    // for a manual Read aloud that allowed a fallback, speak the reply on the
    // client with the webview's own engine instead of showing the failure
    // notice. Returns whether it OWNED this outcome, so the caller skips
    // `reportVoiceFailure`. Rejects a stale request — Stop or a new turn bumped
    // the epoch — so a cancelled reply never starts speaking late, and only
    // fires when client speech is actually available (else the notice stands).
    const tryClientFallback = (requestId: string, slot: string, code: string | undefined, speakable?: string, wasPaused = false): boolean => {
      if (code !== 'voice_unavailable' && code !== 'voice_polly_rejected') return false
      const entry = fallbackRef.current.get(requestId)
      fallbackRef.current.delete(requestId)
      if (!entry) return false
      if (
        entry.epoch !== voiceEpochRef.current ||
        voiceMutedRef.current ||
        slot !== storeFocusedSlot() ||
        !clientSpeechAvailable()
      ) {
        return false
      }
      // Prefer the gateway's own strip_markdown output (`speakable`) so code
      // blocks, tables, widget markup and inline paths are voiced as
      // placeholders, exactly as the gateway path would — falling back to the
      // raw text only if the gateway sent none.
      const spoken = (typeof speakable === 'string' && speakable.trim()) ? speakable : entry.text
      const started = speakOnClient(spoken, {
        onPlaying: playing => {
          clientSpeakingRef.current = playing
          dispatch(setVoicePlaying(playing))
        },
        onError: failCode => reportVoiceFailure({ slot, code: failCode }),
        rate: voiceSpeedMultiplier(speechRateRef.current),
      })
      if (started) {
        clientSpeakingRef.current = true
        // Settling the failed request can clear the pause (nothing left to
        // resume), so the caller reports whether the listener had paused.
        if (wasPaused || isVoicePaused()) {
          dispatch(setVoicePaused(true))
          pauseClientSpeech()
        }
      }
      return started
    }

    // Tears down all output and in-flight requests, leaving the playback
    // context (spoken requests, speech progress) intact.
    const silenceVoice = () => {
      voiceMutedRef.current = true
      voiceEpochRef.current++
      playAttemptRef.current++
      // Any client-side fallback speech shares the one output channel, so Stop,
      // a new manual request, and a new turn must silence it too.
      stopClientSpeech()
      clientSpeakingRef.current = false
      for (const [requestId, slot] of voiceRequestsRef.current) {
        void api.voiceCancel?.(slot, requestId).catch(() => {})
      }
      voiceRequestsRef.current.clear()
      fallbackRef.current.clear()
      if (awaitingAudioRef.current.size) {
        awaitingAudioRef.current.clear()
        dispatch(setVoicePreparing(false))
      }
      pendingVoiceRef.current = null
      synthChainRef.current = Promise.resolve()
      pcmPlayerRef.current?.stop()
      if (activeAudioRef.current) {
        activeAudioRef.current.onended = null
        activeAudioRef.current.onerror = null
        activeAudioRef.current.pause()
        URL.revokeObjectURL(activeAudioRef.current.src)
        activeAudioRef.current = null
      }
      voiceQueueRef.current.forEach(u => URL.revokeObjectURL(u))
      voiceQueueRef.current = []
      voicePlayingRef.current = false
      dispatch(setVoicePlaying(false))
    }

    const stopVoice = () => {
      silenceVoice()
      spokenRef.current = []
    }

    const releaseVoiceOnSocketLoss = () => {
      // Client-side fallback speech does not use the socket — a dropped socket
      // (common on the remote SSH gateways this fallback targets) must not cut
      // it off or raise a false "Read aloud failed". When it is the only thing
      // playing, leave it running and report nothing.
      if (clientSpeakingRef.current && !voiceRequestsRef.current.size && !voicePlayingRef.current) return
      if (!voiceRequestsRef.current.size && !voicePlayingRef.current && !store.getState().chat.voicePlaying) return
      reportVoiceFailure({
        slot: storeFocusedSlot(), code: 'voice_playback_failed',
      })
      // Audio frames have no reconnect replay, so release the incomplete stream.
      stopVoice()
    }

    const getPcmPlayer = () => {
      pcmPlayerRef.current ??= new VoicePcmPlayer(
        playing => dispatch(setVoicePlaying(playing)),
        code => {
          reportVoiceFailure({ slot: storeFocusedSlot(), code })
          // A playback failure affects the stream, not just one 200 ms chunk.
          // Cancel synthesis so later chunks cannot repeatedly raise the same error.
          stopVoice()
        },
        isVoicePaused,
      )
      return pcmPlayerRef.current
    }

    const voiceProgressFor = (slot: string, message: ChatMessage): VoiceProgress | null => {
      const messageId = voiceMessageId(message)
      if (!messageId) return null
      const current = voiceProgressRef.current
      if (!current || current.slot !== slot || current.messageId !== messageId) {
        const next = { slot, messageId, spokenLen: 0 }
        voiceProgressRef.current = next
        return next
      }
      return current
    }

    // `replay` re-submits a saved request on its own, keeping the request
    // boundaries it was first spoken with.
    const enqueueVoiceSynthesis = (slot: string, text: string, replay?: { clientFallback: boolean }) => {
      // The first sentence starts immediately. While it synthesizes, combine
      // completed sentences into the next request to amortize local model startup.
      const pending = pendingVoiceRef.current
      if (!replay && pending && !pending.clientFallback && pending.slot === slot && pending.text.length + text.length < 4000) {
        pending.text += '\n' + text
        return
      }
      const epoch = voiceEpochRef.current
      const request_id = createVoiceRequestId()
      const clientFallback = replay?.clientFallback ?? false
      const request = { slot, text, request_id, clientFallback }
      pendingVoiceRef.current = request
      spokenRef.current.push(request)
      voiceRequestsRef.current.set(request_id, slot)
      awaitAudio(request_id)
      synthChainRef.current = synthChainRef.current.then(async () => {
        if (pendingVoiceRef.current === request) pendingVoiceRef.current = null
        if (epoch !== voiceEpochRef.current || voiceMutedRef.current) return
        try {
          await api.voiceSynthesize(slot, request.text, { request_id, clientFallback })
        } catch {
          if (!voiceRequestsRef.current.delete(request_id)) return
          audioSettled(request_id)
          if (epoch === voiceEpochRef.current && slot === storeFocusedSlot()) {
            reportVoiceFailure({ slot, request_id, code: 'voice_synthesis_failed' })
          }
        }
      })
    }

    // Speaks the current playback context again from its first sentence. The
    // speech progress stays, so a reply that is still streaming under
    // auto-speak continues after the replayed sentences.
    const restartVoice = () => {
      const saved = spokenRef.current.filter(request => request.slot === storeFocusedSlot())
      if (!saved.length) return
      silenceVoice()
      voiceMutedRef.current = false
      spokenRef.current = []
      for (const { slot, text, clientFallback } of saved) {
        enqueueVoiceSynthesis(slot, text, { clientFallback })
      }
    }

    const flushVoiceTail = (slot: string, message: ChatMessage) => {
      const progress = voiceProgressFor(slot, message)
      if (!progress) return
      const remaining = message.content.slice(progress.spokenLen).trim()
      // Mark the whole message consumed so a later completion event cannot
      // reconsider or repeat a tail already queued for speech.
      progress.spokenLen = message.content.length
      if (remaining) enqueueVoiceSynthesis(slot, remaining)
    }

    const playActiveAudio = (audio: HTMLAudioElement) => {
      const attempt = ++playAttemptRef.current
      audio.play().catch(error => {
        if (activeAudioRef.current !== audio || attempt !== playAttemptRef.current) return
        reportVoiceFailure({
          slot: storeFocusedSlot(),
          code: error?.name === 'NotAllowedError' ? 'voice_playback_blocked' : 'voice_playback_failed',
        })
        stopVoice()
      })
    }

    // `summary` mode's one speech request per turn: nothing was streamed, so
    // every reply row of the finished turn goes to the gateway together for a
    // spoken summary, and whatever comes back (the summary, or the joined reply
    // itself when the gateway declined or the request failed) enters the same
    // synthesis chain. Each row is marked consumed first, so a repeated
    // completion event cannot start a second summary. The wait shows as
    // "preparing" with its own id until the text to speak is known; a Stop or
    // a new turn bumps the epoch and the late answer is dropped. The fallback
    // is split the way the streaming path would have spoken it, because one
    // request over the synthesis bound is refused, not spoken.
    const speakSummaryOf = (slot: string, rows: readonly ChatMessage[]) => {
      const unspoken: string[] = []
      for (const row of rows) {
        const id = voiceMessageId(row)
        if (!id || summarizedRef.current.has(id)) continue
        summarizedRef.current.add(id)
        if (row.content.trim()) unspoken.push(row.content.trim())
      }
      // The trailing row also takes the per-message progress record, so the
      // full-mode paths agree that nothing of it is left to speak.
      const tail = rows[rows.length - 1]
      if (tail) {
        const progress = voiceProgressFor(slot, tail)
        if (progress) progress.spokenLen = tail.content.length
      }
      const text = unspoken.join('\n\n')
      if (!text) return
      const epoch = voiceEpochRef.current
      const request_id = createVoiceRequestId()
      awaitAudio(request_id)
      // The whole turn goes to the gateway, which strips its markup before it
      // clips the model input; a cut of the raw markdown here would drop prose
      // the stripped form keeps. Only a real summary replaces the text: an
      // echo (`summarized: false`) means the gateway declined, and then the
      // full reply is spoken, as the setting promises.
      api.voiceSummarize(text, request_id)
        .then(r => (r && r.summarized === true && typeof r.text === 'string' && r.text.trim()) ? r.text : text)
        .catch(() => text)
        .then(spoken => {
          audioSettled(request_id)
          if (epoch !== voiceEpochRef.current || voiceMutedRef.current) return
          for (const part of splitForSynthesis(spoken)) enqueueVoiceSynthesis(slot, part)
        })
    }

    const playNextVoiceChunk = () => {
      if (isVoicePaused() || voicePlayingRef.current || voiceQueueRef.current.length === 0) return
      voicePlayingRef.current = true
      const url = voiceQueueRef.current.shift()!
      const audio = new Audio(url)
      activeAudioRef.current = audio
      const finished = () => {
        URL.revokeObjectURL(url)
        if (activeAudioRef.current !== audio) return
        activeAudioRef.current = null
        voicePlayingRef.current = false
        audio.onended = null
        audio.onerror = null
        if (voiceQueueRef.current.length) playNextVoiceChunk()
        else dispatch(setVoicePlaying(false))
      }
      audio.onended = finished
      audio.onerror = () => {
        if (activeAudioRef.current !== audio) return
        reportVoiceFailure({ slot: storeFocusedSlot(), code: 'voice_playback_failed' })
        stopVoice()
      }
      playActiveAudio(audio)
    }

    const pauseVoice = () => {
      const { voicePlaying, voicePreparing } = store.getState().chat
      if ((!voicePlaying && !voicePreparing) || isVoicePaused()) return
      dispatch(setVoicePaused(true))
      pcmPlayerRef.current?.pause()
      playAttemptRef.current++
      activeAudioRef.current?.pause()
      pauseClientSpeech()
    }

    const resumeVoice = () => {
      if (!isVoicePaused()) return
      dispatch(setVoicePaused(false))
      pcmPlayerRef.current?.resume()
      if (activeAudioRef.current) playActiveAudio(activeAudioRef.current)
      else playNextVoiceChunk()
      resumeClientSpeech()
    }

    // Auto-speak is on for the slot's newest turn.
    const autoSpeaks = (slot: string) => autoSpeakRef.current
      && (!afterDictationRef.current || turnWasDictated(selectSlotMessages(store.getState(), slot)))

    const refreshAutoSpeak = () => {
      api.voiceConfig().then(c => {
        autoSpeakRef.current = !!c.autoSpeak
        afterDictationRef.current = !!c.autoSpeakAfterDictation
        speechRateRef.current = c.rate
        speakModeRef.current = setVoiceSpeakMode(c.speakMode)
      }).catch(() => {})
    }

    return {
      releaseVoiceOnSocketLoss,
      refreshAutoSpeak,
      speakStreamedDelta(slot) {
        // Auto-speak the on-screen slot's newly-streamed sentences once per
        // flush, after the batched content has landed in the store, so the scan
        // reads the post-dispatch streaming content. A crewmate thread's rows
        // live in its own slot list, not `chat.messages`.
        // In `summary` mode nothing is spoken until the turn ends.
        if (!autoSpeaks(slot) || speakModeRef.current === 'summary') return
        const msgs = selectSlotMessages(store.getState(), slot)
        const streaming = [...msgs].reverse().find(m => m.role === 'streaming')
        if (streaming) {
          const progress = voiceProgressFor(slot, streaming)
          if (!progress) return
          if (voiceMutedRef.current) return
          const full = streaming.content
          const lastBound = voiceBoundary(full, progress.spokenLen)
          if (lastBound > progress.spokenLen) {
            const newText = full.slice(progress.spokenLen, lastBound).trim()
            progress.spokenLen = lastBound
            if (newText) enqueueVoiceSynthesis(slot, newText)
          }
        }
      },
      speakSegmentTail(slot) {
        // A segment ends at a tool call; in `summary` mode the summary covers
        // the finished reply, so segments are not spoken on their own.
        if (speakModeRef.current === 'summary') return
        if (autoSpeaks(slot) && !voiceMutedRef.current && slot === storeFocusedSlot()) {
          const streaming = [...selectSlotMessages(store.getState(), slot)].reverse().find(m => m.role === 'streaming')
          if (streaming) flushVoiceTail(slot, streaming)
        }
      },
      speakTurnTail(slot) {
        // Consume the tail while the streaming row still carries the same
        // identity used by sentence-boundary progress tracking.
        if (autoSpeaks(slot) && !voiceMutedRef.current && slot === storeFocusedSlot()) {
          const msgs = selectSlotMessages(store.getState(), slot)
          const crewmate = slot === getMountedMemberThreadSlot()
          if (speakModeRef.current === 'summary') {
            // The same rows `replyOfLastTurn` would read: a crewmate thread's
            // speech, else a drawn assistant row. A compaction or reload
            // notice is an assistant row too; it is not part of the answer,
            // so the summary must not carry it.
            const isReply: LastTurnReply = crewmate
              ? isCrewmateSpeech
              : (m, i, all) => m.role === 'assistant' && !isHiddenReplyAt(m, all, i)
            const isSpokenReply: LastTurnReply = (m, i, all) => isReply(m, i, all) && !isSystemNoticeKind(noticeKindOf(m))
            speakSummaryOf(slot, replyRowsOfLastTurn(msgs, isSpokenReply))
            return
          }
          const last = [...msgs].reverse().find(m => m.role === 'streaming')
            ?? replyOfLastTurn(msgs, crewmate ? isCrewmateSpeech : undefined)
          if (last) flushVoiceTail(slot, last)
        }
      },
      refreshAutoSpeakIfSilent(slot) {
        if ((!autoSpeakRef.current || voiceMutedRef.current) && slot === storeFocusedSlot()) {
          // Re-check config in case it changed
          refreshAutoSpeak()
        }
      },
      resetForNewTurn() {
        stopVoice()
        voiceMutedRef.current = false
        voiceProgressRef.current = null
        summarizedRef.current.clear()
      },
      onVoiceChunk(data) {
        if (voiceMutedRef.current || data.slot !== storeFocusedSlot()) return
        const { audio: b64, audioMime, request_id } = data as { audio: string; audioMime?: string; request_id?: string }
        if (!request_id || voiceRequestsRef.current.get(request_id) !== data.slot) return
        if (b64) {
          try {
            const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0))
            if (audioMime === 'audio/wav' && typeof AudioContext !== 'undefined') {
              getPcmPlayer().enqueue(bytes.buffer)
            } else {
              const blob = new Blob([bytes], { type: audioMime === 'audio/wav' ? 'audio/wav' : 'audio/mpeg' })
              const url = URL.createObjectURL(blob)
              voiceQueueRef.current.push(url)
              dispatch(setVoicePlaying(true))
              playNextVoiceChunk()
            }
          } catch {
            reportVoiceFailure({ slot: data.slot, request_id, code: 'voice_playback_failed' })
          }
        }
        audioSettled(request_id)
      },
      onVoiceComplete(data) {
        const { audio: b64, request_id } = data as { audio?: string; request_id?: string }
        if (voiceMutedRef.current || data.slot !== storeFocusedSlot()) return
        if (!request_id || !voiceRequestsRef.current.delete(request_id)) return
        audioSettled(request_id)
        if (b64) dispatch(setVoiceAudio(b64))
      },
      onVoiceError(data) {
        const { request_id, code, speakable } = data as { request_id?: string; code?: string; speakable?: string }
        if (!request_id || !voiceRequestsRef.current.delete(request_id)) return
        const wasPaused = isVoicePaused()
        audioSettled(request_id)
        if (voiceMutedRef.current || data.slot !== storeFocusedSlot() || code === 'voice_cancelled') return
        // A gateway that cannot synthesize at all: speak on the client instead
        // of surfacing the notice, when this request allowed it. This frame is
        // broadcast BEFORE the HTTP 502 reaches the client, so owning the
        // outcome here is what stops a "Read aloud failed" notice showing while
        // the reply plays locally. `speakable` is the gateway's cleaned text.
        if (tryClientFallback(request_id, data.slot, code, speakable, wasPaused)) return
        reportVoiceFailure({ slot: data.slot, request_id, code: code || 'voice_synthesis_failed' })
      },
      attachWindowEvents() {
        const onVoiceStop = () => {
          stopVoice()
          if (autoSpeakRef.current && typeof AudioContext !== 'undefined') getPcmPlayer().unlock()
        }
        const onVoiceRestart = () => {
          restartVoice()
          if (typeof AudioContext !== 'undefined') getPcmPlayer().unlock()
        }
        const onVoiceStart = (event: Event) => {
          const { slot, request_id, clientFallback, text } = (event as CustomEvent<{ slot: string; request_id: string; clientFallback?: boolean; text?: string }>).detail
          const requestedHere = voiceRequestsRef.current.has(request_id)
          voiceRequestsRef.current.set(request_id, slot)
          if (slot === storeFocusedSlot()) {
            voiceMutedRef.current = false
            // A request this hook did not submit is a manual Read aloud.
            if (!requestedHere && typeof text === 'string') {
              spokenRef.current.push({ slot, text, request_id, clientFallback: !!clientFallback })
            }
            // Pin the fallback eligibility and the current epoch now, so a later
            // Stop / new turn (which bumps the epoch) invalidates it and a
            // cancelled reply cannot start speaking on the client afterwards.
            if (clientFallback && typeof text === 'string') {
              fallbackRef.current.set(request_id, { epoch: voiceEpochRef.current, slot, text })
            }
            awaitAudio(request_id)
            if (typeof AudioContext !== 'undefined') getPcmPlayer().unlock()
          }
        }
        const onVoiceFailed = (event: Event) => {
          const detail = (event as CustomEvent<{ slot: string; request_id: string; code: string; speakable?: string }>).detail
          if (!voiceRequestsRef.current.delete(detail.request_id)) return
          const wasPaused = isVoicePaused()
          audioSettled(detail.request_id)
          // A cancelled request is the outcome Stop asked for, not a failure;
          // the WS frame path above already reads it that way.
          if (detail.code === 'voice_cancelled') return
          if (!voiceMutedRef.current && detail.slot === storeFocusedSlot()) {
            // The HTTP failure can be the first (or only) signal for a path that
            // does not broadcast a WS voice_error frame, so the same fallback
            // decision is made here. tryClientFallback deletes the entry, so the
            // two signals never both speak.
            if (tryClientFallback(detail.request_id, detail.slot, detail.code, detail.speakable, wasPaused)) return
            reportVoiceFailure(detail)
          }
        }
        const onVoiceConfigChanged = (e: Event) => {
          const detail = (e as CustomEvent).detail
          if (typeof detail?.rate === 'string') speechRateRef.current = detail.rate
          if (detail && 'speakMode' in detail) speakModeRef.current = setVoiceSpeakMode(detail.speakMode)
          if (!detail || !('autoSpeak' in detail)) return
          autoSpeakRef.current = !!detail.autoSpeak
          afterDictationRef.current = !!detail.autoSpeakAfterDictation
          if (!autoSpeakRef.current) stopVoice()
        }
        window.addEventListener('voice-stop', onVoiceStop)
        window.addEventListener('voice-pause', pauseVoice)
        window.addEventListener('voice-resume', resumeVoice)
        window.addEventListener('voice-restart', onVoiceRestart)
        window.addEventListener('voice-synthesis-start', onVoiceStart)
        window.addEventListener('voice-synthesis-failed', onVoiceFailed)
        window.addEventListener('voice-config-changed', onVoiceConfigChanged)
        return () => {
          window.removeEventListener('voice-stop', onVoiceStop)
          window.removeEventListener('voice-pause', pauseVoice)
          window.removeEventListener('voice-resume', resumeVoice)
          window.removeEventListener('voice-restart', onVoiceRestart)
          window.removeEventListener('voice-synthesis-start', onVoiceStart)
          window.removeEventListener('voice-synthesis-failed', onVoiceFailed)
          window.removeEventListener('voice-config-changed', onVoiceConfigChanged)
        }
      },
      dispose() {
        stopVoice()
        pcmPlayerRef.current?.close()
        pcmPlayerRef.current = null
      },
    }
  }, [dispatch])
}
