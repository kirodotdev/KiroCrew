/**
 * Where the audio goes with the selected speech provider: the one line of the
 * provider row. The detail is in the guide.
 *
 * Every provider streams: `transcribe` calls Amazon Transcribe Streaming, which
 * creates no transcription job or file in the user's account. The gateway never
 * writes live audio to disk and deletes an uploaded clip once it is transcribed;
 * the only audio copy is the browser tab's in-memory hold of a failed capture
 * (`hooks/voiceTranscriptInbox.ts`). The facts are in
 * `docs/system-specs/modules/stt-streaming.md#retention`.
 */
import type { ReactNode } from 'react'

import { i18nT } from '../../i18n/t'
import { PROVIDER_APPLE, PROVIDER_CODEX, PROVIDER_LOCAL, PROVIDER_TRANSCRIBE } from '../../lib/sttProviders'

export const AI_OPT_OUT_POLICY_URL =
  'https://docs.aws.amazon.com/organizations/latest/userguide/orgs_manage_policies_ai-opt-out.html'

/** The line for *provider*, or `undefined` where Kiro Crew does not know. */
export function sttRetentionNote(provider: string): ReactNode {
  const onDevice = provider === PROVIDER_LOCAL || provider === PROVIDER_APPLE
  const transcribe = provider === PROVIDER_TRANSCRIBE
  const codex = provider === PROVIDER_CODEX
  if (!onDevice && !transcribe && !codex) return undefined
  return (
    <span data-testid="stt-retention-note">
      {codex
        ? i18nT('pages.settings.sttSettings.retention_note_codex')
        : onDevice
        ? i18nT('pages.settings.sttSettings.retention_note_on_device')
        : i18nT('pages.settings.sttSettings.retention_note_transcribe')}
      {transcribe && (
        <>
          {' '}
          <a href={AI_OPT_OUT_POLICY_URL} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline">
            {i18nT('pages.settings.sttSettings.retention_transcribe_opt_out')}
          </a>
        </>
      )}
    </span>
  )
}
