/**
 * One-click upload of an artifact to the user's own store: the publish
 * destination the gateway resolves the neutral default to, offered only when
 * that destination keeps the copy behind the reader's sign-in.
 *
 * A first upload is the Publish panel's publish, PRIVATE. A later one pushes the
 * content only (`overwrite-remote`), a new version of the same copy that leaves
 * the copy's sharing exactly as the destination has it: re-sending the audience
 * Kiro Crew last recorded would restore a reader someone revoked there. A destination that serves links with no
 * sign-in, or an artifact already published somewhere else, keeps the Publish
 * panel as its only route: that one asks before anything goes public, and
 * switching destination needs an unpublish first.
 */
import { createContext, useContext, useEffect, useLayoutEffect, useRef } from 'react'
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight, ChevronDown, ExternalLink, HardDriveUpload, Loader2, MoreHorizontal } from 'lucide-react'
import { api } from '../../api/client'
import { readPublishOutcome } from '../../lib/publishHelpers'
import { safeHttpUrl } from '../../lib/safeUrl'
import { openPopout } from '../../utils/artifactPopout'
import { errMessage } from '../../utils/thunkError'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../ErrorNotice'
import { Btn, IconButton } from '../ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../ui/dropdown-menu'
import type { Artifact, PublishProviderDescriptor } from '../../types'

/** The destination a one-click upload of `kind` goes to, or null when there is none. */
export function useUploadTarget(kind: string | undefined): PublishProviderDescriptor | null {
  const { data } = useQuery({
    queryKey: ['publish-providers', kind],
    queryFn: () => api.getArtifactPublishProviders(kind as string),
    staleTime: 300_000,
    enabled: !!kind,
  })
  const name = data?.default_provider
  if (!name) return null
  const p = data.providers?.find((d) => d.name === name)
  // `public_reachable` is checked for an explicit false: an older gateway omits
  // it, and a link of unknown reach gets the Publish panel's acknowledgment.
  if (!p || !p.capable || p.public_reachable !== false || !p.sharing_model.supports_private) return null
  return p
}

export interface UploadToDrive {
  target: PublishProviderDescriptor
  /** The copy's link once one exists. */
  viewUrl: string | null
  upload: () => void
  pending: boolean
  /** This upload finished (not an earlier one). */
  done: boolean
  error: string | null
}

/** Upload state for one artifact, or null when no one-click upload applies to
 *  it. Takes the artifact before it has loaded, so a page's own hook can call
 *  it ahead of its early returns. */
export function useUploadToDrive(artifact: Artifact | undefined): UploadToDrive | null {
  const qc = useQueryClient()
  const target = useUploadTarget(artifact?.kind)
  const pub = artifact?.publication
  const slug = artifact?.slug ?? ''
  const mutation = useMutation({
    mutationFn: async () => {
      if (!target || !slug) throw new Error('no upload destination')
      // A new version force-pushes over the copy, so a copy someone changed at
      // the destination is left to the viewer, whose banner offers Pull latest
      // or Overwrite with both versions in view.
      if (pub) {
        // Through the viewer's own query, so its banner shows the same answer.
        const status = (await qc.fetchQuery({
          queryKey: ['upstream-status', slug],
          queryFn: () => api.upstreamStatus(slug),
          staleTime: 0,
        })) as { upstream_ahead?: boolean } | null
        if (status?.upstream_ahead) throw new Error(i18nT('pages.artifactsPage.upload_remote_ahead', { provider: target.display_name }))
      }
      const r = (pub
        ? await api.overwriteRemote(slug)
        : await api.publishArtifactToCoreProvider(slug, target.name, 'PRIVATE', [])) as Artifact & {
        error?: string
        overwrite_result?: { overwritten?: boolean; reason?: string }
      }
      if (r?.error) throw new Error(r.error)
      // overwrite-remote answers 200 with `overwritten: false` when nothing was
      // pushed (destination unavailable, its state unreadable), as the viewer's
      // own overwrite reads it.
      if (r?.overwrite_result?.overwritten === false) {
        throw new Error(String(r.overwrite_result.reason || i18nT('pages.artifactDetailPage.could_not_overwrite')))
      }
      // A re-publish whose content push failed still answers 200, with the
      // reason on the publication: that is a failed upload, not a done one.
      const outcome = readPublishOutcome(r as unknown as Record<string, unknown>)
      if (outcome && 'error' in outcome) throw new Error(outcome.error)
      return r
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ['artifacts'] })
      void qc.invalidateQueries({ queryKey: ['artifact', slug] })
      // The viewer's sync banner reads this, as after its own overwrite.
      void qc.invalidateQueries({ queryKey: ['upstream-status', slug] })
    },
  })
  // A viewer reused for another artifact must not show this one's outcome.
  const { reset } = mutation
  useEffect(() => { reset() }, [slug, reset])
  if (!target || !slug) return null
  if (pub && (pub.expired || (pub.provider && pub.provider !== target.name))) return null
  const url = mutation.data?.publication?.view_url || pub?.view_url || ''
  return {
    target,
    viewUrl: url ? safeHttpUrl(url) : null,
    upload: () => { if (!mutation.isPending) mutation.mutate() },
    pending: mutation.isPending,
    done: mutation.isSuccess,
    error: mutation.isError ? (errMessage(mutation.error) || i18nT('components.errorBoundary.something_went_wrong')) : null,
  }
}

function uploadLabel(u: UploadToDrive): string {
  const provider = u.target.display_name
  if (u.pending) return i18nT('pages.artifactsPage.uploading_to_provider', { provider })
  return u.viewUrl
    ? i18nT('pages.artifactsPage.upload_new_version_to_provider', { provider })
    : i18nT('pages.artifactsPage.upload_to_provider', { provider })
}

/** "Upload to" and, once a copy exists, "Open in", as items of a host's menu. */
export function UploadToDriveMenuItems({ u }: { u: UploadToDrive }) {
  return (
    <>
      <DropdownMenuItem onSelect={u.upload} disabled={u.pending}>
        <HardDriveUpload size={13} className="shrink-0 text-muted" aria-hidden="true" />
        <span>{uploadLabel(u)}</span>
      </DropdownMenuItem>
      {u.viewUrl && (
        <DropdownMenuItem asChild>
          <a href={u.viewUrl} target="_blank" rel="noreferrer">
            <ArrowUpRight size={13} className="shrink-0 text-muted" aria-hidden="true" />
            <span>{i18nT('pages.artifactsPage.open_in_provider', { provider: u.target.display_name })}</span>
          </a>
        </DropdownMenuItem>
      )}
    </>
  )
}

/** Whether leaving for chat is safe on the page around a library entry: the
 *  library turns it off while a folder name is being typed, as its own notices do. */
export const UploadHandoffSafe = createContext(true)

/** Why the last upload failed, inline on the entry. The hand-off follows the
 *  page's `UploadHandoffSafe`; the viewer, whose editor can hold an unsaved
 *  buffer, turns it off with `askAgent`. */
export function UploadToDriveError({ u, askAgent }: { u: UploadToDrive | null; askAgent?: boolean }) {
  const pageSafe = useContext(UploadHandoffSafe)
  if (!u?.error) return null
  return (
    <span role="presentation" className="relative z-10 block mt-1" onClick={(e) => e.stopPropagation()}>
      <ErrorNotice
        variant="inline"
        className="whitespace-normal"
        title={i18nT('pages.artifactsPage.upload_to_provider_failed_title', { provider: u.target.display_name })}
        message={u.error}
        askAgent={askAgent ?? pageSafe}
        testId="upload-to-drive-error"
      />
    </span>
  )
}

/** A wide Home row's one upload control, naming the destination: a press
 *  uploads; once a copy exists the same text button opens a menu with a new
 *  version and the copy's link. */
export function UploadToDriveControl({ u }: { u: UploadToDrive }) {
  const label = uploadLabel(u)
  // A first upload swaps the plain button for the menu trigger, and React drops
  // the focus the person had on it; give it to the new trigger, unless they
  // have moved on while the upload ran.
  const wrapRef = useRef<HTMLSpanElement>(null)
  const pressed = useRef(false)
  const hasCopy = Boolean(u.viewUrl)
  useLayoutEffect(() => {
    if (!hasCopy || !pressed.current) return
    pressed.current = false
    const active = document.activeElement
    if (!active || active === document.body) wrapRef.current?.querySelector('button')?.focus()
  }, [hasCopy])
  const press = () => { pressed.current = true; u.upload() }
  const icon = u.pending ? <Loader2 size={13} className="animate-spin" /> : <HardDriveUpload size={13} />
  return (
    // `relative z-10` lifts the control above the row's open button.
    <span ref={wrapRef} role="presentation" className="relative z-10 inline-flex shrink-0" onClick={(e) => e.stopPropagation()}>
      {u.viewUrl ? (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            {/* The same text button after the first upload, now naming the
              * destination and opening the menu, so it still reads as the
              * control just pressed. */}
            <Btn aria-label={label} aria-busy={u.pending || undefined} data-testid="upload-to-drive" className="inline-flex items-center gap-1 text-[12px]">
              {icon}<span>{u.target.display_name}</span><ChevronDown size={12} aria-hidden="true" />
            </Btn>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <UploadToDriveMenuItems u={u} />
          </DropdownMenuContent>
        </DropdownMenu>
      ) : (
        <Btn aria-label={label} aria-busy={u.pending || undefined} aria-disabled={u.pending || undefined} onClick={press} data-testid="upload-to-drive" className="inline-flex items-center gap-1 text-[12px]">
          {icon}<span>{label}</span>
        </Btn>
      )}
    </span>
  )
}

/** Where an entry's pop-out button stood: one "More actions" menu holding the
 *  pop-out and the upload items, so the row keeps the controls it had. */
export function PopoutAndUploadMenu({ a, u }: { a: Artifact; u: UploadToDrive }) {
  return (
    <span role="presentation" className="relative z-10 inline-flex" onClick={(e) => e.stopPropagation()}>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <IconButton aria-label={i18nT('pages.artifactsPage.more_actions')} aria-busy={u.pending || undefined}>
            {u.pending ? <Loader2 size={13} className="animate-spin" /> : <MoreHorizontal size={13} />}
          </IconButton>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => openPopout(a.slug, a.name)}>
            <ExternalLink size={13} className="text-muted shrink-0" aria-hidden="true" />
            <span>{i18nT('pages.artifactsPage.pop_out_to_window')}</span>
          </DropdownMenuItem>
          <UploadToDriveMenuItems u={u} />
        </DropdownMenuContent>
      </DropdownMenu>
    </span>
  )
}

/** One notice for the provider lists the upload offer reads, when any of them
 *  failed: otherwise the offer would vanish with no word and no way back.
 *  `unreadReportedElsewhere`: the page already reports a list that was never
 *  read (the viewer's sync banner, on a published or forked artifact), so this
 *  one keeps to a list that had named a default. */
export function UploadTargetsError({ kinds, askAgent, unreadReportedElsewhere = false }: {
  kinds: string[]
  askAgent: boolean
  unreadReportedElsewhere?: boolean
}) {
  const results = useQueries({
    queries: kinds.map((kind) => ({
      queryKey: ['publish-providers', kind],
      queryFn: () => api.getArtifactPublishProviders(kind),
      staleTime: 300_000,
    })),
  })
  const failed = results.filter((r) => r.isError)
  // Only a build that registers a default destination has this offer, so a
  // failed list is reported unless a read already answered that there is no
  // default (a failed refetch keeps that answer). A list never read is unknown,
  // and says so rather than dropping the upload with no word.
  const unknownOrOffered = failed.some((r) => (!r.data && !unreadReportedElsewhere) || !!r.data?.default_provider)
  if (!unknownOrOffered) return null
  return (
    <div className="mb-4">
      <ErrorNotice
        impact="partial"
        title={i18nT('pages.artifactsPage.upload_destinations_check_failed')}
        message={errMessage(failed[0].error) || i18nT('components.errorBoundary.something_went_wrong')}
        askAgent={askAgent}
        actions={(
          <Btn onClick={() => { for (const r of failed) void r.refetch() }}>
            {i18nT('pages.artifactsPage.retry')}
          </Btn>
        )}
        testId="upload-targets-error"
      />
    </div>
  )
}
