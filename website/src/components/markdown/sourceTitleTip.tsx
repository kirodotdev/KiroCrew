import { useEffect, useId } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api } from '../../api/client'
import { queryClient as dashboardQueryClient } from '../../api/queryClient'
import { InstantTip, useInstantTip } from '../InstantTip'
import { OverlayPortal } from '../overlayRoot'
import { LINK_ADDRESS_DELAY_MS, linkTipHandlers, type AddressTipHandlers } from './linkAddressTip'

/** The react-query key of one source title, by the parser's canonical url. */
export const sourceTitleQueryKey = (url: string) => ['source-title', url] as const

/** The anchor props a source link spreads: the bubble's handlers, plus an
 *  accessible description once a title is known. */
export type SourceTitleTipHandlers = AddressTipHandlers & { 'aria-describedby'?: string }

/**
 * The hover bubble of a source link: `<label>: <title>` once the gateway has
 * answered with a title, and `address` while it is loading or when it answered
 * none or failed.
 *
 * The title is read when the bubble opens, not on render, so a long transcript
 * full of chips costs no provider read until a reader asks. A found title is
 * kept for the page's life under the link's canonical `url` (several links of
 * one change share it), through the dashboard's one client explicitly, so a
 * renderer outside the provider still has the cache. An empty or failed answer
 * is read again on the next open. Hover and keyboard focus open the bubble as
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
  const { tip, tipHandlers } = useInstantTip({ placement: 'flow', openDelayMs: LINK_ADDRESS_DELAY_MS })
  const query = useQuery({
    queryKey: sourceTitleQueryKey(url),
    queryFn: () => api.sourceTitle(url),
    enabled: false,
    staleTime: Infinity,
    gcTime: Infinity,
    retry: false,
  }, dashboardQueryClient)
  const open = tip !== null
  const { refetch } = query
  useEffect(() => {
    if (!open) return
    const key = sourceTitleQueryKey(url)
    if (dashboardQueryClient.getQueryData<{ title?: unknown }>(key)?.title) return
    if (dashboardQueryClient.isFetching({ queryKey: key }) > 0) return
    void refetch()
  }, [open, url, refetch])
  const title = typeof query.data?.title === 'string' ? query.data.title : ''
  const text = title ? t('components.markdownRenderer.source_title_tip', { label, title }) : address
  const handlers: SourceTitleTipHandlers = linkTipHandlers(tipHandlers)
  if (title) handlers['aria-describedby'] = descriptionId
  return {
    handlers,
    bubble: (
      <>
        {title && <OverlayPortal><span id={descriptionId} className="sr-only">{text}</span></OverlayPortal>}
        {/* Keyed by its text: the bubble fits itself to the viewport when it
            mounts, and a title is longer than the address it replaces. */}
        <InstantTip key={text} tip={tip} className={`w-max max-w-[min(28rem,calc(100vw_-_1rem))] ${title ? 'break-words' : 'break-all'}`}>
          {text}
        </InstantTip>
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
