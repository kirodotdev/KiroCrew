import { useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronLeft } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { api, type DashboardLayout } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, Skeleton } from '../../components/ui'
import { useNearViewport } from '../../hooks/useNearViewport'
import { useSandboxDoc } from '../../hooks/useSandboxDoc'
import { useTheme } from '../../hooks/useTheme'
import { useLanguage } from '../../i18n/LanguageProvider'
import { CREW_DASHBOARD_SANDBOX } from '../../lib/crewDashboardSandbox'
import { buildSrcdoc, readThemeVars } from '../../lib/widgetSrcdoc'

/**
 * The layout browser the empty Dashboard tab opens: every page this Bot could show,
 * each running live over invented example data, so a person sees a page before asking
 * for it.
 *
 * NOTHING IS APPLIED FROM HERE, the rule `CrewDashboardEmpty` already keeps. "Use
 * as-is" and "Ask for one like it" only put a prompt in the Bot's chat box through
 * `onAct`; the person edits and sends it, and the Bot applies a page the way it always
 * has. A demo is the gateway's composed body over that page's own `example.json`, so
 * it carries none of this Bot's values, and it runs in the sandbox the tab's own page
 * runs in. A click inside a demo reaches no chat: no host listens to these frames.
 *
 * A demo mounts only once its card comes near the viewport (`useNearViewport`), so
 * a grid of fifteen never starts fifteen live frames at once.
 */

/** Width a grid thumbnail renders the page at, as a multiple of the card's width: the
 *  page lays out at a desktop-ish width and is scaled down to fit. */
const THUMB_SCALE = 3

export default function CrewDashboardLayouts({ slug, member, displayName, onAct, onBack }: {
  slug: string
  /** The exact crew name, as every member route takes it. */
  member: string
  displayName?: string
  /** Put a prompt into this Bot's chat box; the person sends it. */
  onAct: (text: string) => void
  /** Back to the suggestions page. */
  onBack: () => void
}) {
  const { t } = useTranslation()
  const [openId, setOpenId] = useState<string | null>(null)
  const { data, isLoading, isError, isFetching, refetch } = useQuery({
    queryKey: ['member-dashboard-layouts', slug, member],
    queryFn: () => api.memberDashboardLayouts(slug, member),
    staleTime: 5 * 60_000,
  })
  const layouts = data?.layouts ?? []
  const open = openId ? layouts.find((l) => l.id === openId) : undefined
  const name = displayName || member

  return (
    <section
      className="h-full min-h-0 overflow-y-auto p-4"
      aria-label={t('pages.membersPage.dashboard_layouts_heading', { name })}
      data-testid="crew-dashboard-layouts"
    >
      <Btn
        type="button"
        className="mb-3 gap-1 px-2 py-1 text-[13px]"
        onClick={open ? () => setOpenId(null) : onBack}
        data-testid="crew-dashboard-layouts-back"
      >
        <ChevronLeft size={14} aria-hidden="true" />
        {t('pages.membersPage.dashboard_layouts_back')}
      </Btn>
      {open ? (
        <LayoutDetail slug={slug} member={member} layout={open} onAct={onAct} />
      ) : (
        <>
          <h2 className="m-0 text-[15px] font-semibold text-text-strong">
            {t('pages.membersPage.dashboard_layouts_heading', { name })}
          </h2>
          <p className="mb-3 mt-1 text-[13px] text-text">{t('pages.membersPage.dashboard_layouts_lead')}</p>
          {isLoading ? (
            <div role="status" aria-label={t('pages.membersPage.dashboard_loading')} className="grid gap-3 grid-cols-[repeat(auto-fill,minmax(180px,1fr))]">
              {[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-48" />)}
            </div>
          ) : isError ? (
            /* No hand-off: this tab sits beside the Bot's chat box, which may hold an
               unsent draft (a prompt this browser just put there, or one the person is
               typing); "Ask the agent" would navigate away and discard it. */
            <ErrorNotice
              message={t('pages.membersPage.dashboard_layouts_error')}
              testId="crew-dashboard-layouts-error"
              footer={
                <Btn type="button" onClick={() => { void refetch() }} disabled={isFetching}>
                  {t('pages.membersPage.dashboard_layouts_retry')}
                </Btn>
              }
            />
          ) : (
            <ul className="m-0 grid list-none gap-3 p-0 grid-cols-[repeat(auto-fill,minmax(180px,1fr))]">
              {layouts.map((layout) => (
                <li
                  key={layout.id}
                  className="relative flex flex-col overflow-hidden rounded-xl border border-border bg-card hover:border-accent focus-within:border-accent"
                  data-testid="crew-dashboard-layout"
                >
                  {layout.demo ? (
                    <LayoutDemo slug={slug} member={member} layout={layout} compact />
                  ) : (
                    <div aria-hidden className="h-36 border-b border-border bg-bg" />
                  )}
                  <div className="flex flex-col gap-1 p-3">
                    {/* The whole card is this one control: its ::after covers the card,
                        thumbnail included, and the thumbnail takes no pointer events. */}
                    <button
                      type="button"
                      className="text-left text-[14px] font-semibold text-text-strong after:absolute after:inset-0 after:content-[''] focus-visible:outline-2 focus-visible:outline-accent"
                      onClick={() => setOpenId(layout.id)}
                      data-testid="crew-dashboard-layout-open"
                    >
                      {layout.title}
                    </button>
                    {/* Clamped: a first sentence written for agents can run long; the full one is on the layout's own view. */}
                    <span className="line-clamp-3 text-[12.5px] leading-snug text-text">{layout.question}</span>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  )
}

function LayoutDetail({ slug, member, layout, onAct }: {
  slug: string
  member: string
  layout: DashboardLayout
  onAct: (text: string) => void
}) {
  const { t } = useTranslation()
  return (
    <div className="flex flex-col gap-3" data-testid="crew-dashboard-layout-detail">
      <div>
        <h2 className="m-0 text-[15px] font-semibold text-text-strong">{layout.title}</h2>
        <p className="m-0 mt-1 text-[13px] text-text">{layout.question}</p>
      </div>
      {layout.demo ? (
        <LayoutDemo slug={slug} member={member} layout={layout} />
      ) : (
        <p className="m-0 text-[13px] text-muted" data-testid="crew-dashboard-layout-no-demo">
          {t('pages.membersPage.dashboard_layouts_no_demo')}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Btn
          type="button"
          primary
          onClick={() => onAct(t('pages.membersPage.dashboard_layouts_use_prompt', { id: layout.id }))}
          data-testid="crew-dashboard-layout-use"
        >
          {t('pages.membersPage.dashboard_layouts_use')}
        </Btn>
        <Btn
          type="button"
          onClick={() => onAct(t('pages.membersPage.dashboard_layouts_adapt_prompt', { id: layout.id }))}
          data-testid="crew-dashboard-layout-adapt"
        >
          {t('pages.membersPage.dashboard_layouts_adapt')}
        </Btn>
      </div>
      <p className="m-0 text-[12px] text-muted">{t('pages.membersPage.dashboard_empty_prompts_lead')}</p>
    </div>
  )
}

/** One page running over its example read, mounted once it is near the viewport. */
function LayoutDemo({ slug, member, layout, compact = false }: {
  slug: string
  member: string
  layout: DashboardLayout
  /** A scaled, non-interactive thumbnail for the grid, rather than the full page. */
  compact?: boolean
}) {
  const { t } = useTranslation()
  const ref = useRef<HTMLDivElement>(null)
  const near = useNearViewport(ref, '100px 0px')
  const { theme, colorTheme, themeVersion } = useTheme()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const themeVars = useMemo(() => readThemeVars(), [theme, colorTheme, themeVersion])
  const { resolved: locale } = useLanguage()
  const { data, isError } = useQuery({
    queryKey: ['member-dashboard-layout-demo', slug, member, layout.id, locale],
    queryFn: () => api.memberDashboardLayoutDemo(slug, member, layout.id, locale),
    enabled: near,
    // The example is a file in the build; it changes only with the gateway.
    staleTime: Infinity,
  })
  // `offlineScripts`, as the tab's own page: the CDN script origins are dropped, so a
  // demo draws with exactly what the real page would have.
  const srcdoc = useMemo(
    () => (data?.html ? buildSrcdoc({ html: data.html, themeVars, mode: theme, offlineScripts: true }) : null),
    [data?.html, themeVars, theme],
  )
  const mint = useSandboxDoc(srcdoc)
  const title = t('pages.membersPage.dashboard_layouts_demo_title', { title: layout.title })
  return (
    <div
      ref={ref}
      className={compact
        ? 'relative h-36 overflow-hidden border-b border-border bg-bg'
        : 'relative h-[min(560px,70vh)] overflow-hidden rounded-lg border border-border bg-bg'}
      data-testid={compact ? 'crew-dashboard-layout-thumb' : 'crew-dashboard-layout-demo'}
    >
      {mint.url ? (
        <iframe
          src={mint.url}
          sandbox={CREW_DASHBOARD_SANDBOX}
          title={title}
          className={compact ? 'pointer-events-none absolute left-0 top-0 origin-top-left border-none' : 'h-full w-full border-none'}
          style={compact
            ? { colorScheme: theme, width: `${THUMB_SCALE * 100}%`, height: `${THUMB_SCALE * 100}%`, transform: `scale(${1 / THUMB_SCALE})` }
            : { colorScheme: theme }}
          // A thumbnail is a picture of the page: out of the tab order and the
          // accessibility tree, since the card's own button names the layout.
          tabIndex={compact ? -1 : undefined}
          aria-hidden={compact || undefined}
          data-testid="crew-dashboard-layout-frame"
        />
      ) : isError || mint.failed || mint.stalled ? (
        // `partial`: the card and its buttons still work; only the picture is missing.
        // No hand-off: the Bot's chat box beside this tab may hold an unsent draft (a
        // prompt this browser put there); "Ask the agent" would navigate away and
        // discard it.
        <div className="p-2">
          <ErrorNotice
            variant="inline"
            impact="partial"
            message={t('pages.membersPage.dashboard_layouts_demo_error')}
            testId="crew-dashboard-layout-demo-error"
          />
        </div>
      ) : (
        <Skeleton aria-hidden className="h-full w-full rounded-none" />
      )}
    </div>
  )
}
