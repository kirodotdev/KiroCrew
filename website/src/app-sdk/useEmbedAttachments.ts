/**
 * Attachments for the ChatEmbed composer: paste, drop and a file picker stage
 * files through the gateway's composer upload (`POST /api/upload/file`), and
 * the staged paths ride the send the same way the main chat's do (image lines
 * plus `meta.files`, built by chat-core's `buildOutgoingTurn`).
 *
 * Upload, staging and send-time recovery live in chat-core's store-free
 * `useComposerAttachments`. This adapter supplies only what is the app's:
 *
 * - the grant. The upload writes to the gateway's disk, so the transport
 *   carries `upload` only when the host's declared API paths cover the upload
 *   path (`useAppKitTransport`). Nothing grants it by default. Without it the
 *   attach control is hidden, and a pasted or dropped file shows the refusal
 *   notice instead of failing silently. A host that hides attachments
 *   (`hide={['attach']}`) gets the same ungranted behaviour whatever it
 *   declares: hiding never adds a grant, and a paste or drop must not stage a
 *   file the host chose not to offer;
 * - the transport's `upload`: the app's scoped client, so the same
 *   declared-path check that gates every other call gates the upload too.
 */
import { useCallback } from 'react'
import { COMPOSER_UPLOAD_PATH } from '../utils/composerUpload'
import { useComposerAttachments, type ComposerAttachments } from '../chat-core/composer/useComposerAttachments'
import type { ChatTransport } from '../chat-core/transport/chatTransport'
import { i18nT } from '../i18n/t'

/** The composer upload endpoint. A host opts in by declaring it. */
export const EMBED_UPLOAD_PATH = COMPOSER_UPLOAD_PATH

export type EmbedAttachments = ComposerAttachments

/** Never called: `granted` is false whenever there is no upload. */
const NO_UPLOAD = (): Promise<Response> => Promise.reject(new Error('upload not granted'))

export function useEmbedAttachments(upload: ChatTransport<unknown>['upload'], slotKey: string, hidden = false): EmbedAttachments {
  const granted = !hidden && upload != null
  // The shared hook reads `post` through a ref, so a new function is fine.
  const post = upload ?? NO_UPLOAD
  // Name the dashboard page that accepts files by its own rail label
  // (`nav.sessions`, the `/chat` surface), so the notice and the sidebar agree
  // in every language. Text only: a link would navigate away from this
  // embed's staged files.
  const deniedNotice = useCallback(
    () => i18nT('appSdk.chatEmbed.attachments_not_allowed', { page: i18nT('nav.sessions') }),
    [],
  )
  return useComposerAttachments({ resetKey: slotKey, granted, post, deniedNotice })
}
