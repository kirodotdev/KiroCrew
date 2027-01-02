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
import { cutSteeringNotes } from '../../app-sdk/protocol/steering'
import { VoicePcmPlayer, voiceBoundary, voiceSentences, createVoiceRequestId } from '../../lib/voicePlayback'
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
import { silencesRepliesOf, speaksRepliesBySentence, speaksRepliesOf, speaksRepliesWithFallback } from '../../lib/autoSpeakSlots'
import { duplexLive, interruptDuplex, sayDuplex } from '../../lib/duplexVoice'
import { noteAudible, noteReplyComplete, noteReplyStart, noteSpoken, noteVoiceCut, noteVoiceIdle, noteWords, personPauses } from '../../lib/spokenLines'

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
  /** The gateway adopted a `voice_reply` change made elsewhere: re-read it,
   *  and stop a reply being read when auto-speak is now off, as turning the
   *  switch off in this tab does. */
  followVoiceConfig(): void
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

/** What a sentence has to itself before the next one is made beside it: two at once take
 *  longer each, and the first one is what the person waits for. */
const HEAD_START_MS = 500
const headStart = () => new Promise<void>(wake => { setTimeout(wake, HEAD_START_MS) })

export function useVoicePlayback(dispatch: AppDispatch): VoicePlayback {
  /** Audio element chunks waiting to play, each with its synthesis request. */
  const voiceQueueRef = useRef<{ url: string; spoken: string }[]>([])
  const voicePlayingRef = useRef(false)
  const pcmPlayerRef = useRef<VoicePcmPlayer | null>(null)
  // The PCM player has scheduled audio still to play.
  const pcmPlayingRef = useRef(false)
  const voiceEpochRef = useRef(0)
  const voiceRequestsRef = useRef(new Map<string, string>())
  // Requests started with a client-speech fallback allowed: the manual Read
  // aloud, and the sentences of a chat a view speaks with it. Keyed by request
  // id, each entry pins the playback epoch at start and the text to speak, and
  // whether it is one of this hook's own sentences, which the client speaks
  // after the one before rather than in its place. The playback owner consults
  // this to decide a `voice_unavailable` outcome (speak on the client or show
  // the failure notice) from whichever signal arrives first (the WS
  // `voice_error` frame or the HTTP failure), and a stale epoch (Stop / new
  // turn bumped it) is rejected.
  const fallbackRef = useRef(new Map<string, { epoch: number; slot: string; text: string; queue: boolean }>())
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
  // Speech offsets belong to one concrete message. A segment for another slot
  // must not reset the active message, and a new post-tool segment must start
  // from zero even while the previous message remains in the transcript.
  const voiceProgressRef = useRef<VoiceProgress | null>(null)
  const voiceMutedRef = useRef(false)  // suppress incoming chunks after interrupt
  // The requests of the current playback context in the order they were
  // spoken, for Restart. A new context (Stop, a new turn, a new manual Read
  // aloud, a slot change) empties it through `stopVoice`.
  const spokenRef = useRef<VoiceRequest[]>([])
  const synthChainRef = useRef<Promise<unknown>>(Promise.resolve())  // serialize TTS calls
  // Settles once every synthesis asked for has.
  const askedRef = useRef<Promise<unknown>>(Promise.resolve())
  // The sentences made two at a time and not settled yet, in the order they are read, each
  // with what came for it while it was not the first of them.
  const lanesRef = useRef(new Map<string, (() => void)[]>())
  // The sentence asked for last, and whether a duplex provider read it. A sentence the
  // other one reads waits until that one has ended: their players know nothing of each other.
  const lastAskedRef = useRef<{ id: string; duplex: boolean } | null>(null)
  const quietWaitersRef = useRef<(() => void)[]>([])
  // What came for the voice while it waits for the person's phrase, in order, and the
  // request that waits for them no more.
  const heldRef = useRef<(() => void)[] | null>(null)
  const begunRef = useRef<string | null>(null)

  return useMemo<VoicePlayback>(() => {
    const isVoicePaused = () => store.getState().chat.voicePaused
    // What a request reads aloud, for the echo comparison (`noteAudible`).
    const textOf = (requestId: string | null) => (requestId ? spokenRef.current.find(r => r.request_id === requestId)?.text ?? null : null)
    // What a player reads aloud now, null for nothing. All of them sound in one device, as late as the PCM player does.
    // That one ends a line before the loudspeaker does; a media element (Chromium's) and the webview's voice can have *waited*.
    const notePlays = (spoken: string | null, waited = false) => noteAudible(spoken, Date.now(), pcmPlayerRef.current?.latency() ?? null, waited)

    const sounding = () => voiceQueueRef.current.length > 0 || voicePlayingRef.current || pcmPlayingRef.current || clientSpeakingRef.current
    const lastAskedEnded = () => !sounding() && !voiceRequestsRef.current.has(lastAskedRef.current?.id ?? '')
    const wakeQuietWaiters = () => {
      if (lastAskedEnded()) quietWaitersRef.current.splice(0).forEach(wake => wake())
    }

    // Nothing plays, waits in a queue or is still being synthesized: a complete
    // reply that was not cut has played to its end (`lib/spokenLines.ts`).
    const replyEndedIfDone = () => {
      wakeQuietWaiters()
      if (
        sounding() || voiceRequestsRef.current.size
        || awaitingAudioRef.current.size || pendingVoiceRef.current
      ) return
      noteVoiceIdle()
    }

    /** Whether *event*, *requestId*'s next, waits for its turn: made side by side, sentences
     *  are still played, and settled, one after the other. */
    const waitsForTurn = (requestId: string, event: () => void): boolean => {
      const waiting = lanesRef.current.get(requestId)
      const [first] = lanesRef.current.keys()
      if (!waiting || first === requestId) return false
      waiting.push(event)
      return true
    }

    /** Take *requestId* off the open requests: whether it was one. Once the event that
     *  settled it is handled, what came for the sentence after it goes on. */
    const settle = (requestId: string): boolean => {
      if (lanesRef.current.delete(requestId)) queueMicrotask(() => {
        const [next] = lanesRef.current.values()
        for (const event of next?.splice(0) ?? []) event()
      })
      return voiceRequestsRef.current.delete(requestId)
    }

    /** Whether *play*, *requestId*'s next event, waits: the person began to speak while its
     *  first audio was made. Whatever comes meanwhile waits behind it, in order. */
    const waitsForPerson = (requestId: string, play: () => void): boolean => {
      if (heldRef.current) {
        heldRef.current.push(play)
        return true
      }
      const pause = begunRef.current === requestId || sounding() ? null : personPauses()
      begunRef.current = requestId
      if (!pause) return false
      const held = heldRef.current = [play]
      void pause.then(() => {
        if (heldRef.current !== held) return
        heldRef.current = null
        for (const next of held) next()
      })
      return true
    }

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
    const tryClientFallback = (requestId: string, slot: string, code: string | undefined, speakable?: string, wasPaused = false, words?: string): boolean => {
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
      if (typeof words === 'string' && words) noteWords(spoken, words, 'reading')
      const started = speakOnClient(spoken, {
        onPlaying: playing => {
          clientSpeakingRef.current = playing
          if (!playing) notePlays(null, true)
          dispatch(setVoicePlaying(playing))
          if (!playing) replyEndedIfDone()
        },
        // The engine may still be saying an earlier sentence when this one
        // is queued: this one plays once it starts.
        onStart: () => notePlays(spoken, true),
        // Speech the webview stopped short of its end: the reply was not
        // heard to its end either.
        onCut: () => noteVoiceCut(true),
        onError: failCode => reportVoiceFailure({ slot, code: failCode }),
        rate: voiceSpeedMultiplier(speechRateRef.current),
        queue: entry.queue,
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
      noteVoiceCut(true)
      voiceMutedRef.current = true
      voiceEpochRef.current++
      playAttemptRef.current++
      // Any client-side fallback speech of a chat shares the one output channel, so Stop,
      // a new manual request, and a new turn must silence it too. The live voice ends its own.
      if (clientSpeakingRef.current) stopClientSpeech()
      clientSpeakingRef.current = false
      const stopped = interruptDuplex()
      for (const [requestId, slot] of voiceRequestsRef.current) {
        if (requestId !== stopped) void api.voiceCancel?.(slot, requestId).catch(() => {})
      }
      voiceRequestsRef.current.clear()
      fallbackRef.current.clear()
      if (awaitingAudioRef.current.size) {
        awaitingAudioRef.current.clear()
        dispatch(setVoicePreparing(false))
      }
      pendingVoiceRef.current = null
      heldRef.current = null
      synthChainRef.current = askedRef.current = Promise.resolve()
      lanesRef.current.clear()
      pcmPlayerRef.current?.stop()
      if (activeAudioRef.current) {
        activeAudioRef.current.onended = null
        activeAudioRef.current.onerror = null
        activeAudioRef.current.pause()
        URL.revokeObjectURL(activeAudioRef.current.src)
        activeAudioRef.current = null
      }
      voiceQueueRef.current.forEach(({ url }) => URL.revokeObjectURL(url))
      voiceQueueRef.current = []
      voicePlayingRef.current = false
      pcmPlayingRef.current = false
      notePlays(null)
      dispatch(setVoicePlaying(false))
      lastAskedRef.current = null
      wakeQuietWaiters()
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
        playing => {
          pcmPlayingRef.current = playing
          dispatch(setVoicePlaying(playing))
          if (!playing) replyEndedIfDone()
        },
        code => {
          reportVoiceFailure({ slot: storeFocusedSlot(), code })
          // A playback failure affects the stream, not just one 200 ms chunk.
          // Cancel synthesis so later chunks cannot repeatedly raise the same error.
          stopVoice()
        },
        isVoicePaused,
        spoken => notePlays(spoken),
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
    // boundaries it was first spoken with. A chat a view speaks with the
    // client fallback (the desktop agent panel's Speak replies) has each of its
    // sentences spoken by the webview when the gateway cannot synthesize. A
    // chat whose view needs what plays by the sentence gets one request per
    // sentence, however many sentences arrive together.
    const enqueueVoiceSynthesis = (slot: string, text: string, replay?: { clientFallback: boolean }) => {
      if (!speaksRepliesBySentence(slot)) {
        enqueueVoiceRequest(slot, text, replay)
        return
      }
      for (const sentence of voiceSentences(text)) enqueueVoiceRequest(slot, sentence, replay)
    }

    /** The sentence asked for last has been heard to its end; false when the reply was
     *  stopped meanwhile. */
    const previousEnded = async (epoch: number) => {
      if (!lastAskedEnded()) await new Promise<void>(wake => { quietWaitersRef.current.push(wake) })
      return epoch === voiceEpochRef.current
    }

    const enqueueVoiceRequest = (slot: string, text: string, replay?: { clientFallback: boolean }) => {
      noteSpoken(text)
      const clientFallback = replay?.clientFallback ?? speaksRepliesWithFallback(slot)
      // The first sentence starts immediately. While it synthesizes, combine
      // completed sentences into the next request to amortize local model
      // startup, only into one that may fall back to the client as this may,
      // and never for a chat whose view needs what plays by the sentence.
      const pending = pendingVoiceRef.current
      if (!replay && pending && pending.clientFallback === clientFallback && pending.slot === slot && pending.text.length + text.length < 4000 && !speaksRepliesBySentence(slot)) {
        pending.text += '\n' + text
        return
      }
      const epoch = voiceEpochRef.current
      const request_id = createVoiceRequestId()
      const request = { slot, text, request_id, clientFallback }
      pendingVoiceRef.current = request
      spokenRef.current.push(request)
      voiceRequestsRef.current.set(request_id, slot)
      awaitAudio(request_id)
      synthChainRef.current = synthChainRef.current.then(async () => {
        if (pendingVoiceRef.current === request) pendingVoiceRef.current = null
        if (epoch !== voiceEpochRef.current || voiceMutedRef.current) return
        if (lastAskedRef.current && lastAskedRef.current.duplex !== duplexLive() && !await previousEnded(epoch)) return
        // Nothing plays yet: the voice does not begin over the person.
        const pause = lastAskedEnded() ? personPauses() : null
        if (pause) {
          const paused = await pause
          if (epoch !== voiceEpochRef.current) return
          // It has waited its longest: its audio does not wait again.
          if (!paused) begunRef.current = request_id
        }
        if (duplexLive()) {
          // The duplex provider reads it. A sentence it did not read goes on to
          // synthesis, in its place, once what it read before has been heard.
          getPcmPlayer().unlock()
          // The gateway's cleaned form is for the provider alone. Text-to-speech gets the
          // reply's own text, whose markup it takes out itself: twice would lose words.
          let read = request.text
          const how = await sayDuplex(request_id, request.text, {
            onSentence: text => { read = text },
            onAudio: (audio, words) => {
              if (words) noteWords(read, words)
              playback.onVoiceChunk({ slot, request_id, audio, audioMime: 'audio/wav', sentence: read })
            },
          })
          if (epoch !== voiceEpochRef.current) return
          if (how !== 'tts') {
            lastAskedRef.current = { id: request_id, duplex: true }
            if (how === 'cut') noteVoiceCut(true)
            playback.onVoiceComplete({ slot, request_id })
            return
          }
          if (lastAskedRef.current && !await previousEnded(epoch)) return
        }
        lastAskedRef.current = { id: request_id, duplex: false }
        const synthesize = async () => {
          try {
            await api.voiceSynthesize(slot, request.text, { request_id, clientFallback })
          } catch {
            const failed = () => {
              if (waitsForTurn(request_id, failed)) return
              if (heldRef.current) {
                heldRef.current.push(failed)
                return
              }
              if (!settle(request_id)) return
              noteVoiceCut()
              audioSettled(request_id)
              wakeQuietWaiters()
              if (epoch === voiceEpochRef.current && slot === storeFocusedSlot()) {
                reportVoiceFailure({ slot, request_id, code: 'voice_synthesis_failed' })
              }
            }
            failed()
          }
        }
        // A chat read by the sentence has the next one made while this one still is, never
        // more than two at once.
        const two = speaksRepliesBySentence(slot)
        if (two) lanesRef.current.set(request_id, [])
        const before = askedRef.current
        const asked = synthesize()
        askedRef.current = Promise.all([before, asked])
        await (two ? Promise.race([asked, Promise.all([before, headStart()])]) : asked)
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
      noteReplyStart()
      for (const { slot, text, clientFallback } of saved) {
        enqueueVoiceSynthesis(slot, text, { clientFallback })
      }
    }

    /** What of a reply is read aloud: its text without the steering notes, and while it
     *  is `growing` without the one still arriving. A place in it stays one as it grows. */
    const speechOf = (message: ChatMessage, growing: boolean) => cutSteeringNotes(message.content, growing).said

    const flushVoiceTail = (slot: string, message: ChatMessage) => {
      const progress = voiceProgressFor(slot, message)
      if (!progress) return
      const speech = speechOf(message, false)
      const remaining = speech.slice(progress.spokenLen).trim()
      // Mark the whole message consumed so a later completion event cannot
      // reconsider or repeat a tail already queued for speech.
      progress.spokenLen = speech.length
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

    const playNextVoiceChunk = () => {
      if (isVoicePaused() || voicePlayingRef.current || voiceQueueRef.current.length === 0) return
      voicePlayingRef.current = true
      const { url, spoken } = voiceQueueRef.current.shift()!
      const audio = new Audio(url)
      activeAudioRef.current = audio
      notePlays(spoken, true)
      const finished = () => {
        URL.revokeObjectURL(url)
        if (activeAudioRef.current !== audio) return
        activeAudioRef.current = null
        voicePlayingRef.current = false
        audio.onended = null
        audio.onerror = null
        if (voiceQueueRef.current.length) playNextVoiceChunk()
        else {
          notePlays(null, true)
          dispatch(setVoicePlaying(false))
          replyEndedIfDone()
        }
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

    // Auto-speak is on for the slot's newest turn, or a view speaks this slot's
    // replies on its own switch (the desktop agent panel's Speak replies).
    const autoSpeaks = (slot: string) => speaksRepliesOf(slot) || (autoSpeakRef.current && !silencesRepliesOf(slot)
      && (!afterDictationRef.current || turnWasDictated(selectSlotMessages(store.getState(), slot))))

    // Each read carries a number; a response that a later read or a local
    // settings change has passed is dropped, so a slow older answer cannot
    // restore an obsolete preference.
    let voiceConfigRead = 0
    const refreshAutoSpeak = (stopWhenOff = false) => {
      const read = ++voiceConfigRead
      api.voiceConfig().then(c => {
        if (read !== voiceConfigRead) return
        const wasOn = autoSpeakRef.current
        autoSpeakRef.current = !!c.autoSpeak
        afterDictationRef.current = !!c.autoSpeakAfterDictation
        speechRateRef.current = c.rate
        // Only the switch going from on to off ends a reading, as in this tab's
        // own Settings: a rate change must not cut off a Read aloud.
        if (stopWhenOff && wasOn && !autoSpeakRef.current) stopVoice()
      }).catch(() => {})
    }

    const playback: VoicePlayback = {
      releaseVoiceOnSocketLoss,
      refreshAutoSpeak: () => refreshAutoSpeak(),
      followVoiceConfig: () => refreshAutoSpeak(true),
      speakStreamedDelta(slot) {
        // Auto-speak the on-screen slot's newly-streamed sentences once per
        // flush, after the batched content has landed in the store, so the scan
        // reads the post-dispatch streaming content. A crewmate thread's rows
        // live in its own slot list, not `chat.messages`.
        if (!autoSpeaks(slot)) return
        const msgs = selectSlotMessages(store.getState(), slot)
        const streaming = [...msgs].reverse().find(m => m.role === 'streaming')
        if (streaming) {
          const progress = voiceProgressFor(slot, streaming)
          if (!progress) return
          if (voiceMutedRef.current) return
          const full = speechOf(streaming, true)
          const lastBound = voiceBoundary(full, progress.spokenLen, speaksRepliesBySentence(slot))
          if (lastBound > progress.spokenLen) {
            const newText = full.slice(progress.spokenLen, lastBound).trim()
            progress.spokenLen = lastBound
            if (newText) enqueueVoiceSynthesis(slot, newText)
          }
        }
      },
      speakSegmentTail(slot) {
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
          const last = [...msgs].reverse().find(m => m.role === 'streaming')
            ?? replyOfLastTurn(msgs, crewmate ? isCrewmateSpeech : undefined)
          if (last) flushVoiceTail(slot, last)
          // The whole reply is with speech now; it may even have played already.
          noteReplyComplete()
          replyEndedIfDone()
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
        noteReplyStart()
        voiceMutedRef.current = false
        voiceProgressRef.current = null
      },
      onVoiceChunk(data) {
        if (voiceMutedRef.current || data.slot !== storeFocusedSlot()) return
        const { audio: b64, audioMime, request_id, sentence, words } = data as { audio: string; audioMime?: string; request_id?: string; sentence?: unknown; words?: unknown }
        if (!request_id || voiceRequestsRef.current.get(request_id) !== data.slot) return
        if (waitsForTurn(request_id, () => playback.onVoiceChunk(data))) return
        if (b64 && waitsForPerson(request_id, () => playback.onVoiceChunk(data))) return
        // What the chunk voices, for the record of what played: the text the
        // gateway says it spoke (markup taken out), else the request's own.
        const spoken = typeof sentence === 'string' && sentence.trim() ? sentence : textOf(request_id) ?? ''
        if (typeof words === 'string' && words) noteWords(spoken, words, 'reading')
        if (b64) {
          try {
            const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0))
            if (audioMime === 'audio/wav' && typeof AudioContext !== 'undefined') {
              getPcmPlayer().enqueue(bytes.buffer, spoken)
            } else {
              const blob = new Blob([bytes], { type: audioMime === 'audio/wav' ? 'audio/wav' : 'audio/mpeg' })
              const url = URL.createObjectURL(blob)
              voiceQueueRef.current.push({ url, spoken })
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
        if (!request_id || voiceMutedRef.current || data.slot !== storeFocusedSlot()) return
        if (waitsForTurn(request_id, () => playback.onVoiceComplete(data))) return
        if (heldRef.current) {
          heldRef.current.push(() => playback.onVoiceComplete(data))
          return
        }
        if (!settle(request_id)) return
        audioSettled(request_id)
        if (b64) dispatch(setVoiceAudio(b64))
        replyEndedIfDone()
      },
      onVoiceError(data) {
        const { request_id, code, speakable, words } = data as { request_id?: string; code?: string; speakable?: string; words?: string }
        if (!request_id || waitsForTurn(request_id, () => playback.onVoiceError(data))) return
        // The client may read it instead, and that is a voice too.
        if ((heldRef.current || fallbackRef.current.has(request_id)) && waitsForPerson(request_id, () => playback.onVoiceError(data))) return
        if (!settle(request_id)) return
        const wasPaused = isVoicePaused()
        audioSettled(request_id)
        const shown = !voiceMutedRef.current && data.slot === storeFocusedSlot() && code !== 'voice_cancelled'
        // A gateway that cannot synthesize at all: speak on the client instead
        // of surfacing the notice, when this request allowed it. This frame is
        // broadcast BEFORE the HTTP 502 reaches the client, so owning the
        // outcome here is what stops a "Read aloud failed" notice showing while
        // the reply plays locally. `speakable` is the gateway's cleaned text.
        if (shown && tryClientFallback(request_id, data.slot, code, speakable, wasPaused, words)) return
        // A sentence that failed to synthesize, and that the client does not
        // read instead, was never heard.
        noteVoiceCut()
        wakeQuietWaiters()
        if (shown) reportVoiceFailure({ slot: data.slot, request_id, code: code || 'voice_synthesis_failed' })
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
              // A message read aloud is a whole reply of its own.
              noteReplyStart()
              noteSpoken(text)
              noteReplyComplete()
            }
            // Pin the fallback eligibility and the current epoch now, so a later
            // Stop / new turn (which bumps the epoch) invalidates it and a
            // cancelled reply cannot start speaking on the client afterwards.
            if (clientFallback && typeof text === 'string') {
              fallbackRef.current.set(request_id, { epoch: voiceEpochRef.current, slot, text, queue: requestedHere })
            }
            awaitAudio(request_id)
            if (typeof AudioContext !== 'undefined') getPcmPlayer().unlock()
          }
        }
        const onVoiceFailed = (event: Event) => {
          const detail = (event as CustomEvent<{ slot: string; request_id: string; code: string; speakable?: string; words?: string }>).detail
          if (waitsForTurn(detail.request_id, () => onVoiceFailed(event))) return
          if ((heldRef.current || fallbackRef.current.has(detail.request_id)) && waitsForPerson(detail.request_id, () => onVoiceFailed(event))) return
          if (!settle(detail.request_id)) return
          const wasPaused = isVoicePaused()
          audioSettled(detail.request_id)
          const shown = !voiceMutedRef.current && detail.slot === storeFocusedSlot()
          // The HTTP failure can be the first (or only) signal for a path that
          // does not broadcast a WS voice_error frame, so the same fallback
          // decision is made here. tryClientFallback deletes the entry, so the
          // two signals never both speak.
          if (shown && tryClientFallback(detail.request_id, detail.slot, detail.code, detail.speakable, wasPaused, detail.words)) return
          // Not read by the client either: the sentence was never heard.
          noteVoiceCut()
          wakeQuietWaiters()
          if (shown) reportVoiceFailure(detail)
        }
        const onVoiceConfigChanged = (e: Event) => {
          const detail = (e as CustomEvent).detail
          if (typeof detail?.rate === 'string') speechRateRef.current = detail.rate
          if (!detail || !('autoSpeak' in detail)) return
          voiceConfigRead++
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
    return playback
  }, [dispatch])
}
