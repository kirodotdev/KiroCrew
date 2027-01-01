/**
 * A decision card's paint: the base style of the page its Bot drew, and the picture that holds a
 * backdrop faint. Style text and SVG markup only, never words; the modules that use it stay checked.
 */

/** A serif card's title font. */
export const SERIF = "ui-serif, Georgia, 'Songti SC', 'Noto Serif SC', serif"

const FONTS =
  "--font-sans:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Noto Sans SC',sans-serif;" +
  "--font-serif:ui-serif,Georgia,'Songti SC','Noto Serif SC',serif;" +
  '--font-mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace'

interface PageColours { surface: string; ink: string; muted: string; accent: string }

/** The page's base style: its card's four colours, and a still picture. */
export function pageCss(c: PageColours): string {
  return (
    // The same scheme as the frame element's own: a frame of another scheme is painted opaque.
    `:root{color-scheme:light;--surface:${c.surface};--ink:${c.ink};--muted:${c.muted};--accent:${c.accent};${FONTS}}` +
    '*,*::before,*::after{box-sizing:border-box;animation:none!important;transition:none!important}' +
    'html,body{margin:0;background:transparent;color:var(--ink);font:14px/1.45 var(--font-sans);overflow-wrap:break-word}' +
    // A drawing with a width of its own shrinks to a narrower card, and a picture keeps its shape.
    'p{margin:0}body>*,svg,img{max-width:100%}' +
    ':where(img[width]){height:auto}:where(img){object-fit:contain}'
  )
}

/** The four colours of a card without its own: the dashboard's, or the system's where a theme sets none. */
export function themeColours(v: Record<string, string>): PageColours {
  return { surface: v['--card'] || 'Canvas', ink: v['--text'] || 'CanvasText', muted: v['--muted'] || 'GrayText', accent: v['--accent'] || 'CanvasText' }
}

/** The most any point of the backdrop shows behind the card's words. The gateway measures them
 *  against it (`ART_SHOWS` in `decision_card_look.py`). */
const ART_SHOWS = 0.2
/** Alpha as it is up to `ART_SHOWS`, and no more past it: the table's points are 0.2 apart. */
const ART_CAP = [0, ...Array<number>(1 / ART_SHOWS).fill(ART_SHOWS)].join(' ')

/** The picture at *href*, 1000 wide and *height* tall, held to `ART_SHOWS`. */
export function cappedSvg(href: string, height: number): string {
  const size = `width="1000" height="${height}"`
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" ${size}>` +
    '<filter id="cap" x="0" y="0" width="100%" height="100%" color-interpolation-filters="sRGB">' +
    `<feComponentTransfer><feFuncA type="table" tableValues="${ART_CAP}"/></feComponentTransfer></filter>` +
    `<image ${size} filter="url(#cap)" href="${href}"/></svg>`
  )
}

/** All but a rim of 6px, where the dashboard writes nothing. */
export const RIM = 'polygon(evenodd, 0 0, 100% 0, 100% 100%, 0 100%, 0 0, 6px 6px, 6px calc(100% - 6px), calc(100% - 6px) calc(100% - 6px), calc(100% - 6px) 6px, 6px 6px)'
