import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { RotateCcw } from 'lucide-react'
import { Btn } from '../ui'
import { fmtNumber } from '../../i18n/format'
import { deepActiveElement } from '../../utils/editableTarget'
import { startLaundry, type LaundryHandle, type LaundryText } from './engine'
import './laundry.css'

/** How long a wait surface stays up before the game appears on its own. */
export const WAIT_GAME_DELAY_MS = 30_000


/**
 * Something to do while the dashboard waits for its gateway: a laundry-folding
 * game, the way a browser offers a game while the network is down.
 *
 * The host-offline cover is its only mount. The cover keeps its status text
 * above the game. Space starts the game early when focus is on the page itself.
 */
export function WaitGame({ className = '' }: { className?: string }) {
  const [shown, setShown] = useState(false)
  const short = useShortWindow()
  const offered = !short
  useEffect(() => {
    if (shown || !offered) return
    const timer = window.setTimeout(() => setShown(true), WAIT_GAME_DELAY_MS)
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== ' ' || e.repeat || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return
      const isPage = (node: EventTarget | null) => node === document.body || node === document.documentElement
      const origin = e.composedPath()[0]
      if (!isPage(deepActiveElement()) || (origin instanceof Element && !isPage(origin))) return
      e.preventDefault()
      setShown(true)
    }
    // Capture phase: a host that stops keys from bubbling must not hide Space from this.
    window.addEventListener('keydown', onKey, true)
    return () => { window.clearTimeout(timer); window.removeEventListener('keydown', onKey, true) }
  }, [shown, offered])
  return shown ? <LaundryGame className={className} /> : null
}

function useShortWindow() {
  const query = '(max-height: 480px)'
  const [short, setShort] = useState(() => typeof window.matchMedia === 'function' && window.matchMedia(query).matches)
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const mq = window.matchMedia(query)
    const on = () => setShort(mq.matches)
    on()
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])
  return short
}

function LaundryGame({ className }: { className: string }) {
  const { t, i18n } = useTranslation()
  const rootRef = useRef<HTMLDivElement>(null)
  const handle = useRef<LaundryHandle | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  const helpId = useId()
  // Read by the engine at the moment it shows or speaks a line, so a language
  // switch reaches the next message without restarting the game.
  const text = useRef<LaundryText>(null as unknown as LaundryText)
  text.current = {
    folded: (n: number) => t('app.laundry_stacked', { value: fmtNumber(n) }),
    item_basket: t('app.laundry_item_basket'),
    item_table: t('app.laundry_item_table'),
    item_part_folded: t('app.laundry_item_part_folded'),
    item_folded: t('app.laundry_item_folded'),
    placed_table: t('app.laundry_placed_table'),
    placed_basket: t('app.laundry_placed_basket'),
    placed_pile: t('app.laundry_placed_pile'),
    fold_done: t('app.laundry_fold_done'),
    fold_step: t('app.laundry_fold_step'),
    fold_first: t('app.laundry_fold_first'),
    table_full: t('app.laundry_table_full'),
    picked_up: t('app.laundry_picked_up'),
    put_back: t('app.laundry_put_back'),
    over_basket: t('app.laundry_over_basket'),
    over_table: t('app.laundry_over_table'),
    over_pile: t('app.laundry_over_pile'),
    pile: t('app.laundry_pile'),
    ghost: t('app.laundry_ghost'),
    pile_full: t('app.laundry_pile_full'),
    started_over: t('app.laundry_started_over'),
  }
  useEffect(() => {
    const root = rootRef.current
    if (!root) return
    const h = startLaundry(root, { text: () => text.current })
    if (!h) { setUnavailable(true); return }
    handle.current = h
    return () => { h.stop(); handle.current = null }
  }, [])
  // The engine wrote its counter and item labels once; a language switch (also one made in another tab) rewrites them.
  // After the render, so `text.current` already holds the new language's strings.
  useEffect(() => { handle.current?.retext() }, [i18n.language])
  if (unavailable) return null
  const resetGame = t('app.laundry_reset_game')
  return (
    <div
      ref={rootRef}
      data-testid="wait-game"
      className={`laundry-game ${className}`}
      tabIndex={-1}
      role="group"
      aria-label={t('app.laundry_label')}
      aria-describedby={helpId}
    >
      <canvas aria-hidden="true" />
      <p className="laundry-sr" id={helpId}>{t('app.laundry_help')}</p>
      <div className="laundry-keys" />
      <div className="laundry-chrome">
        <div className="laundry-hud">
          <p className="laundry-count" />
          <Btn className="min-h-9 gap-1.5" aria-keyshortcuts="R" onClick={() => handle.current?.restart()}>
            <RotateCcw size={16} aria-hidden="true" /> {resetGame}
          </Btn>
        </div>
        <p className="laundry-hint" aria-hidden="true">{t('app.laundry_hint')}</p>
      </div>
      <p className="laundry-toast" aria-hidden="true" />
      <div className="laundry-caption">
        <p className="laundry-caption-hint">{t('app.laundry_pointer_hint')}</p>
      </div>
      <p className="laundry-sr laundry-live" aria-live="polite" />
    </div>
  )
}
