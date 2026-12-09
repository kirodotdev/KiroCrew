/**
 * What a canvas embed's pointer shows, for the canvas page (`CanvasArtifactBody`):
 * `artifact:<slug>` draws that artifact as its own viewer does, and
 * `dashboard:<bot slug>` draws that Bot's Dashboard page. Both are live: an
 * artifact is the shared `['artifact', slug]` read, refetched when it changes, and a
 * dashboard is the Dashboard tab's own frame.
 *
 * A header names the target and opens it in full. Below the readable zoom
 * (`live` false) only the header and a short line are drawn, so a zoomed-out
 * board does not run a frame per card.
 */
import { useQuery } from '@tanstack/react-query'
import { BarChart3, ExternalLink, FileText } from 'lucide-react'
import { lazy, Suspense, useRef, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

import { api } from '../../api/client'
import type { MemberRosterRow } from '../../api/client/agents'
import { useArtifactLiveReload } from '../../hooks/useArtifactLiveReload'
import type { Artifact } from '../../types'
import { ArtifactBodyIframe, ArtifactBodyImage, ArtifactBodyNative } from '../ArtifactBody'
import ErrorBoundary from '../ErrorBoundary'

const CrewDynamicDashboard = lazy(() => import('../../pages/members/CrewDynamicDashboard'))

const FILL = { height: '100%' }

/** `[kind, ref]` for a pointer this page can draw, or null. */
export function embedTarget(file: string): ['artifact' | 'dashboard', string] | null {
  const at = file.indexOf(':')
  if (at < 1) return null
  const kind = file.slice(0, at)
  const ref = file.slice(at + 1)
  if (!ref) return null
  return kind === 'artifact' || kind === 'dashboard' ? [kind, ref] : null
}

function Card({ icon, name, href, children }: { icon: ReactNode; name: string; href: string; children: ReactNode }) {
  const { t } = useTranslation()
  return (
    <div className="flex h-full w-full flex-col">
      <div className="flex shrink-0 items-center gap-2 border-b border-border px-3 py-2 text-sm">
        <span className="text-muted" aria-hidden>{icon}</span>
        <span className="min-w-0 flex-1 truncate font-medium text-text">{name}</span>
        <a href={href} target="_blank" rel="noopener noreferrer" data-canvas-ui
          className="flex items-center gap-1 text-xs text-accent hover:underline">
          {t('components.canvas.embed_open')} <ExternalLink size={12} aria-hidden />
        </a>
      </div>
      <div className="relative min-h-0 flex-1 overflow-hidden">{children}</div>
    </div>
  )
}

function Note({ text }: { text: string }) {
  return <div className="flex h-full items-center justify-center p-3 text-center text-xs text-muted">{text}</div>
}

function ArtifactEmbed({ slug, live }: { slug: string; live: boolean }) {
  const { t } = useTranslation()
  const preview = useRef<HTMLDivElement | null>(null)
  const query = useQuery<Artifact>({ queryKey: ['artifact', slug], queryFn: () => api.artifact(slug), staleTime: 10_000 })
  const art = query.data
  useArtifactLiveReload(slug, art?.source_path, live)
  const name = art?.name ?? slug
  const href = `/artifacts/${encodeURIComponent(slug)}`
  let body: ReactNode
  if (query.isError) body = <Note text={t('components.canvas.embed_missing')} />
  else if (!art) body = <Note text={t('components.canvas.embed_loading')} />
  else if (!live) body = <Note text={t('components.canvas.embed_zoom_in')} />
  else if (art.kind === 'image') body = <ArtifactBodyImage artifact={art} slug={slug} heightStyle={FILL} />
  else if (art.kind === 'widget' || art.kind === 'html') body = <ArtifactBodyIframe artifact={art} slug={slug} heightStyle={FILL} />
  // A canvas inside a canvas is opened, not drawn: it could hold this board itself.
  else if (art.kind === 'canvas' || art.kind === 'webapp' || art.kind === 'dashboard') body = <Note text={t('components.canvas.embed_open_to_see')} />
  else {
    body = <ArtifactBodyNative kind={art.kind} content={art.content ?? ''} editing={false} onChange={() => {}}
      previewRef={preview} heightStyle={FILL} flush />
  }
  return <Card icon={<FileText size={14} />} name={name} href={href}>{body}</Card>
}

function DashboardEmbed({ slug, live }: { slug: string; live: boolean }) {
  const { t } = useTranslation()
  const roster = useQuery<{ members: MemberRosterRow[] }>({ queryKey: ['canvas-embed', 'members'], queryFn: () => api.members(), staleTime: 60_000 })
  const row = roster.data?.members.find(m => m.slug === slug)
  const name = row?.name ?? slug
  const href = `/members?member=${encodeURIComponent(name)}`
  let body: ReactNode
  if (roster.isError || (roster.data && !row)) body = <Note text={t('components.canvas.embed_missing')} />
  else if (!row) body = <Note text={t('components.canvas.embed_loading')} />
  else if (!live) body = <Note text={t('components.canvas.embed_zoom_in')} />
  else {
    body = (
      <ErrorBoundary>
        <Suspense fallback={<Note text={t('components.canvas.embed_loading')} />}>
          <CrewDynamicDashboard target={{ kind: 'member', slug, member: row.name }} displayName={row.name} />
        </Suspense>
      </ErrorBoundary>
    )
  }
  return <Card icon={<BarChart3 size={14} />} name={t('components.canvas.embed_dashboard_of', { name })} href={href}>{body}</Card>
}

/** The canvas page's embed renderer (`CanvasEditor`'s `renderEmbed`). */
export default function CanvasEmbedBody({ file, live }: { file: string; live: boolean }) {
  const target = embedTarget(file)
  if (!target) return null
  return target[0] === 'artifact'
    ? <ArtifactEmbed slug={target[1]} live={live} />
    : <DashboardEmbed slug={target[1]} live={live} />
}
