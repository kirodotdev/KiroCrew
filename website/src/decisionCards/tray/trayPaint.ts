/**
 * The tray's CSS value templates: masks, a clip and a transition, built from lengths the caller
 * has already written as CSS. Paint only, never words; the modules that use it stay checked.
 */
import { ASK_TURN_MS, EASE_GROW } from './constants'

/** The dimmed page under an open card; a card beside a phone's open one is dimmed the same. */
export const DIM = 'bg-[color-mix(in_srgb,var(--bg)_62%,var(--decision-scrim-tint))] [[data-mode=dark]_&]:bg-black/50'

/** A button in the line under a phone's open cards, its glyph `CARD_GLYPH_PX`: drawn 36 px high, and pressed at 44 by 44. */
export const CARD_BUTTON = 'relative transition-colors w-11 h-9 p-0 justify-center border-0 rounded-full bg-transparent text-muted hover:bg-bg-hover after:absolute after:inset-x-0 after:-inset-y-1'
/** A button of the tray itself. Colours only move: a transition of every property holds it hidden for the frame it takes focus in. */
export const TRAY_BUTTON = 'relative transition-colors w-[26px] h-[26px] p-0 justify-center border-0 bg-transparent text-muted hover:bg-bg-hover'
/** The bin once it asks (`DeclineKey`, which lays the red under its glyph), and the line round the card it means: over the card and inside its edge, since a phone's row cuts what is past it. */
export const ASKED_KEY = 'text-danger-fg hover:bg-transparent'
export const ASKED_CARD = 'absolute inset-0 z-[2] pointer-events-none rounded-[var(--card-radius,14px)] border-2'
/**
 * Each of *props* turning with the bin: one time and one curve for all of it, and turned round from where it stands.
 * Colours and lengths only: at an opacity or a transform WebKit splits the page into layers, and shows it without the card until they are painted.
 */
export function askTurn(reduced: boolean, ...props: string[]): string {
  return reduced ? 'none' : props.map(p => `${p} ${ASK_TURN_MS}ms cubic-bezier(${EASE_GROW.join(', ')})`).join(', ')
}

/** The page's own colour under the dimming, whole for *px* from the bottom and gone at the top: nothing of the input box shows round the cards. */
export function footFade(px: number): string {
  return `linear-gradient(to top, var(--bg) ${px}px, transparent)`
}

/** The row ends' fade turning on and off. */
export const FADE_TRANSITION = '--tray-fade-l 150ms, --tray-fade-r 150ms'

/** A filled disc of radius *r* centred *s* in from its box's corner, edged over one pixel from *inner* to *outer*. */
export function discImage(r: string, s: string, inner: string, outer: string): string {
  return `radial-gradient(circle ${r} at ${s} ${s}, black ${inner}, transparent ${outer})`
}

/** An end's colour in the row's mask: black while the end in custom property *v* is off (0), clear while it is on (1). */
export function endCut(v: string): string {
  return `color-mix(in srgb, black calc((1 - var(${v})) * 100%), transparent)`
}

/** The row's mask: each end fades from *left* / *right* over *a* to *b* in from that side. */
export function fadeImage(left: string, right: string, a: number, b: number): string {
  return `linear-gradient(to right, ${left} ${a}px, black ${b}px, black calc(100% - ${b}px), ${right} calc(100% - ${a}px))`
}

/** The number's plate as the count becomes the icon's: *share* of it is there. */
export function countPlate(share: number): string {
  return `color-mix(in srgb, var(--accent-subtle) ${(share * 100).toFixed(1)}%, transparent)`
}

/** A card's ground (or its ring) on its way to the pill: *share* of its own colour, the rest the tray's *plate*. */
export function groundMix(ground: string, plate: string, share: number): string {
  return `color-mix(in srgb, ${ground} ${(share * 100).toFixed(1)}%, ${plate})`
}

/** The tray fading out and then leaving the tab order (*gone*), or fading back in. */
export function awayTransition(ms: number, ease: string, gone: boolean): string {
  return gone ? `opacity ${ms}ms ${ease}, visibility 0s linear ${ms}ms` : `opacity ${ms}ms ${ease}`
}

/** A clip open 60 px past the box on three sides, cut at *x*, stepping to *over* down the box's own height. */
export function stepClip(x: string, over: string): string {
  return `polygon(-60px -60px, ${x} -60px, ${x} 0px, ${over} 0px, ${over} 100%, ${x} 100%, ${x} calc(100% + 60px), -60px calc(100% + 60px))`
}
