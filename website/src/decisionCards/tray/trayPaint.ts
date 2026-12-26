/**
 * The tray's CSS value templates: masks, a clip and a transition, built from lengths the caller
 * has already written as CSS. Paint only, never words; the modules that use it stay checked.
 */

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

/** A clip open 60 px past the box on three sides, cut at *x*, stepping to *over* down the box's own height. */
export function stepClip(x: string, over: string): string {
  return `polygon(-60px -60px, ${x} -60px, ${x} 0px, ${over} 0px, ${over} 100%, ${x} 100%, ${x} calc(100% + 60px), -60px calc(100% + 60px))`
}
