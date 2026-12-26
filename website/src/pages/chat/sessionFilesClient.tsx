/**
 * The reads the chat's "Edited" list makes, as one injectable client.
 *
 * `SessionFilesList` reads a session's edited files, and the recorded texts of
 * one edit, through this client, so the same list can be hosted by an app
 * (`app-sdk/SessionChanges.tsx`) with a client built over that app's scoped
 * transport.
 *
 * With no provider in context the list uses the dashboard's own client: a
 * dashboard surface never provides one.
 */
import { createContext, useContext, type ReactNode } from 'react'
import { api } from '../../api/client'
import type { SessionFileDiffPayload, SessionFilesPayload } from '../../api/client/files'

export interface SessionFilesClient {
  sessionFiles(slot: string): Promise<SessionFilesPayload>
  sessionFileDiff(slot: string, path: string): Promise<SessionFileDiffPayload>
}

/** The dashboard's client. Each member calls through `api` at call time, so a
 *  test that mocks the client module sees each call with its own arguments. */
export const DASHBOARD_SESSION_FILES_CLIENT: SessionFilesClient = {
  sessionFiles: (...args) => api.sessionFiles(...args),
  sessionFileDiff: (...args) => api.sessionFileDiff(...args),
}

/** The recorded change is held as stored whole sides: the gateway says
 *  `snapshot`, or names a side's blob. Only the dashboard can open them,
 *  through the paged diff's `snapshot` base. Beside them `before` / `after` are
 *  the record's excerpt windows when `available`, else no text at all, so no
 *  consumer may draw an empty pair (an empty `before` would read as a new file). */
export function isSnapshotBackedDiff(diff: SessionFileDiffPayload): boolean {
  return diff.snapshot === true || !!diff.before_blob || !!diff.after_blob
}

/** The identity of one recorded change held as stored sides: when it was
 *  recorded (the Edited row's `ts`) and the blobs it names. A newer edit of
 *  the same file differs in both, so a view keyed by it reads that edit. */
export function recordedChangeId(changedAt: string | undefined, diff: SessionFileDiffPayload): string {
  return [changedAt ?? '', diff.before_blob ?? '', diff.after_blob ?? ''].join('|')
}

const SessionFilesClientContext = createContext<SessionFilesClient | null>(null)

export function SessionFilesClientProvider({ client, children }: { client: SessionFilesClient; children: ReactNode }) {
  return <SessionFilesClientContext.Provider value={client}>{children}</SessionFilesClientContext.Provider>
}

/** The client the nearest host provided, else the dashboard's own. */
export function useSessionFilesClient(): SessionFilesClient {
  return useContext(SessionFilesClientContext) ?? DASHBOARD_SESSION_FILES_CLIENT
}
