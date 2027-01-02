import { useEffect, useId, useRef, useState, type RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { isPermissionRefusal } from '../../api/apiError'
import { api } from '../../api/client'
import { SOURCE_TITLE_QUERY_KEY } from '../../api/client/sourceControl'
import { queryClient as dashboardQueryClient } from '../../api/queryClient'
import { isRelayedPane } from '../../lib/basePath'
import { queryReadFailed } from '../../utils/queryReadFailed'
import ErrorNotice from '../ErrorNotice'
import { InstantTip, useInstantTip } from '../InstantTip'
import { OverlayPortal } from '../overlayRoot'
import { Popover, PopoverAnchor, PopoverContent } from '../ui/popover'
import { LINK_ADDRESS_DELAY_MS, linkTipHandlers, type AddressTipHandlers } from './linkAddressTip'

/** The react-query key of one source title, by the parser's canonical url. */
export const sourceTitleQueryKey = (url: string) => [...SOURCE_TITLE_QUERY_KEY, url] as const

/** The anchor props a source link spreads: the bubble's handlers, plus an
 *  accessible description once a title is known. */
export type SourceTitleTipHandlers = AddressTipHandlers & { 'aria-describedby'?: string }

/**
 * The hover bubble of a source link: `<label>: <title>` once the gateway has
 * answered with a title, and `address`, clamped to three lines, while it is
 * loading or when it answered none or failed; while this link's failure
 * notice is open, the notice shows the address in the bubble's place.
 *
 * The title is read when the bubble opens, not on render, so a long transcript
 * full of chips costs no provider read until a reader asks. A found title is
 * kept under the link's canonical `url` (several links of one change share it)
 * until the page goes or the caller may have changed (`callerMayHaveChanged`
 * resets every title and a read in flight, and one still waiting at the read
 * gate is never sent), through the dashboard's one client
 * explicitly, so a renderer outside the provider still has the cache. An empty
 * or failed answer is read again on the next open; a non-owner's refusal is an
 * empty answer.
 * A relayed pane reads nothing and keeps the address: the hub's relay refuses
 * this owner route.
 *
 * A failure of the read this link's open started or joined opens a notice
 * when it lands while the bubble is open, in the bubble's place; one that
 * lands with the bubble closed opens nothing, and the next open reads again.
 * The notice closes with the bubble (the pointer or focus leaving, Escape, a
 * scroll that moves the link, another link's bubble opening), so at most one
 * shows; a caller change closes it too. It holds no control, so closing it
 * never leaves focus inside it. It renders in a popover anchored to the link
 * and portalled to the pane's overlay root, outside the rendered document, so
 * a selection there, which a comment saves as its quote, never holds it. It
 * shows the start of the link's address, three lines at most, as the bubble
 * does, so the notice itself still shows where the link goes and a long
 * address cannot grow it past the screen.
 *
 * Hover and keyboard focus open the bubble as
 * for any link (`useLinkAddressTip`), and a link an app's preview card answers
 * gets that card instead.
 *
 * Unlike the address bubble, a known title is also the anchor's accessible
 * description: the address is already in the `href`, the title is not, and the
 * bubble exists only while it is open.
 */
function useSourceTitleTip(url: string, label: string, address: string): { handlers: SourceTitleTipHandlers; bubble: React.ReactNode } {
  const { t } = useTranslation()
  const descriptionId = useId()
  const { tip, tipHandlers, hide } = useInstantTip({ placement: 'flow', openDelayMs: LINK_ADDRESS_DELAY_MS })
  const query = useQuery({
    queryKey: sourceTitleQueryKey(url),
    queryFn: ({ signal }) => api.sourceTitle(url, signal).catch((e: unknown) => {
      if (isPermissionRefusal(e)) return { title: '' }
      throw e
    }),
    enabled: false,
    staleTime: Infinity,
    gcTime: Infinity,
    retry: false,
    networkMode: 'always',
  }, dashboardQueryClient)
  const open = tip !== null
  // The url and its failure count at this bubble's latest open; null while
  // it is closed, so the render that opens it, or that changes its url,
  // counts no failure from before.
  const [openErrors, setOpenErrors] = useState<{ url: string; count: number } | null>(null)
  const anchorRef = useRef<HTMLElement | null>(null)
  const { refetch } = query
  useEffect(() => {
    if (!open || isRelayedPane()) { setOpenErrors(null); return }
    const key = sourceTitleQueryKey(url)
    setOpenErrors({ url, count: dashboardQueryClient.getQueryState(key)?.errorUpdateCount ?? 0 })
    if (dashboardQueryClient.getQueryData<{ title?: unknown }>(key)?.title) return
    if (dashboardQueryClient.isFetching({ queryKey: key }) > 0) return
    void refetch()
  }, [open, url, refetch])
  const noticeOpen = open && openErrors !== null && openErrors.url === url && query.errorUpdateCount > openErrors.count && queryReadFailed(query)
  const title = typeof query.data?.title === 'string' ? query.data.title : ''
  const text = title ? t('components.markdownRenderer.source_title_tip', { label, title }) : address
  const addressLine = <span className="line-clamp-3">{address}</span>
  const linkHandlers = linkTipHandlers(tipHandlers)
  // The two events that open the bubble also name the anchor the notice's
  // popover points at, so the link gains no wrapper element.
  const handlers: SourceTitleTipHandlers = {
    ...linkHandlers,
    onMouseEnter: (e) => { anchorRef.current = e.currentTarget; linkHandlers.onMouseEnter?.(e) },
    onFocus: (e) => { anchorRef.current = e.currentTarget; linkHandlers.onFocus?.(e) },
  }
  if (title) handlers['aria-describedby'] = descriptionId
  const failed = t('components.markdownRenderer.source_title_failed')
  return {
    handlers,
    bubble: (
      <>
        {title && <OverlayPortal><span id={descriptionId} className="sr-only">{text}</span></OverlayPortal>}
        {/* Keyed by its text: the bubble fits itself to the viewport when it
            mounts, and a title is longer than the address it replaces. */}
        <InstantTip key={text} tip={noticeOpen ? null : tip} className={`w-max max-w-[min(28rem,calc(100vw_-_1rem))] ${title ? 'break-words' : 'break-all'}`}>
          {title ? text : addressLine}
        </InstantTip>
        {open && (
          <Popover open={noticeOpen}>
            <PopoverAnchor virtualRef={anchorRef as RefObject<HTMLElement>} />
            <PopoverContent
              side="bottom"
              align="start"
              collisionPadding={8}
              aria-label={failed}
              className="w-[300px] max-w-[80vw]"
              onOpenAutoFocus={(e) => e.preventDefault()}
              onCloseAutoFocus={(e) => e.preventDefault()}
              // Radix marks the key handled, so the bubble's own Escape listener skips it.
              onEscapeKeyDown={() => hide()}
              // A host row may open on click (a notification), and a click in a
              // portal still bubbles to it through React, so a click on the
              // notice stops here.
              onClick={(e) => e.stopPropagation()}
            >
              {/* No hand-off: this renderer also draws pull request comments, where
                  the thread's reply box holds an unsaved draft the navigation
                  would discard. */}
              <ErrorNotice
                impact="minor"
                testId="source-title-error"
                message={failed}
                footer={addressLine}
              />
            </PopoverContent>
          </Popover>
        )}
      </>
    ),
  }
}

/** A source link with its title bubble. `children` renders the anchor from the
 *  handlers it must spread; the bubble follows it. A separate component, so a
 *  plain link mounts no title query. */
export function SourceTitleTip({ url, label, address, children }: {
  url: string
  label: string
  address: string
  children: (handlers: SourceTitleTipHandlers) => React.ReactNode
}) {
  const { handlers, bubble } = useSourceTitleTip(url, label, address)
  return <>{children(handlers)}{bubble}</>
}
