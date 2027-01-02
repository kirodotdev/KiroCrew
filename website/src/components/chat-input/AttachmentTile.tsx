import type { ReactNode, Ref } from 'react'
import { X, type LucideIcon } from 'lucide-react'
import { fileTypeIcon, fileTypeLabel } from '../../lib/fileTypeIcon'

/** The one tile shape every composer attachment uses: staged file, folder and
 *  upload in flight. Same 64px height as an image tile, so the tray row keeps
 *  one height and an upload finishing does not move its neighbours. */
export const TILE_BOX = 'group/preview relative shrink-0 h-16 rounded-lg bg-bg-elevated ring-1 ring-inset ring-border'

/** The corner control shared by every tile: by default the top-right ✕ that
 *  removes a staged file or cancels an upload. An image tile puts its Annotate
 *  pencil in the bottom-right corner in the same look, above the "resized"
 *  bar that spans the tile's bottom edge. */
export function TileCornerButton({ label, onClick, icon: Icon = X, corner = 'top' }: {
  label: string
  onClick: (e: React.MouseEvent<HTMLButtonElement>) => void
  icon?: LucideIcon
  corner?: 'top' | 'bottom'
}) {
  const place = corner === 'top' ? '-top-1.5 z-10' : '-bottom-1.5 z-20'
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      onClick={onClick}
      className={`absolute ${place} -right-1.5 grid place-items-center size-5 rounded-full bg-bg-elevated ring-1 ring-border text-muted hover:text-text cursor-pointer focus-ring-accent`}
    ><Icon size={12} aria-hidden="true" /></button>
  )
}

/** Short labels without duplicate counters use ordinary end truncation. */
const UNSPLIT_MAX = 14
/** How much of the name before its extension (or a folder's `/`) stays visible. */
const STEM_TAIL = 4
/** The most characters the tail ever holds, whatever the label: a dot early in
 *  the name (`kiro-cli_1.2.3_linux_amd64`), a long extension or a long counter
 *  would otherwise give a tail wider than the name column. */
export const MAX_TAIL = 10

/** Where `label` splits into an ellipsizing head and a tail that always shows:
 *  the ` (2)` counter `buildFileLabels` gives a repeated upload name, else the
 *  extension (or a folder's trailing `/`) and up to {@link STEM_TAIL} characters
 *  before it, never more than {@link MAX_TAIL} characters in all. The labels
 *  that tell two tiles apart differ at the END, so an end ellipsis would draw
 *  them the same. `null` means show the label whole. */
export function labelTailSplit(label: string): [head: string, tail: string] | null {
  const counter = /\s\(\d+\)$/.exec(label)
  // Even short names can overflow with wide glyphs: preserve duplicate counters.
  if (!counter && label.length <= UNSPLIT_MAX) return null
  let cut: number
  if (counter) {
    cut = counter.index
  } else if (label.endsWith('/')) {
    cut = label.length - 1 - STEM_TAIL
  } else {
    // An extension is a dot inside the last segment, not one that starts it (`.env`).
    const dot = label.lastIndexOf('.')
    const end = dot > label.lastIndexOf('/') + 1 ? dot : label.length
    cut = end - STEM_TAIL
  }
  cut = Math.max(cut, label.length - MAX_TAIL)
  // Never split a surrogate pair (an emoji): move the cut past its second half.
  const unit = label.charCodeAt(cut)
  if (unit >= 0xdc00 && unit <= 0xdfff) cut += 1
  return cut > 0 ? [label.slice(0, cut), label.slice(cut)] : null
}

/** The tile's name line, ellipsized in the MIDDLE so its tail stays readable.
 *  The test id sits on the element whose text is the whole label. */
export function TileLabel({ label }: { label: string }) {
  const split = labelTailSplit(label)
  if (!split) return <span data-testid="attach-tile-label" className="font-medium truncate">{label}</span>
  return (
    <span data-testid="attach-tile-label" className="flex min-w-0 font-medium">
      <span className="min-w-0 truncate">{split[0]}</span>
      {/* max-w-full + overflow-hidden: wide glyphs (CJK, emoji) in a capped tail still cannot paint past the column. */}
      <span data-attach-tile-label-tail="" className="shrink-0 max-w-full overflow-hidden whitespace-pre">{split[1]}</span>
    </span>
  )
}

/** A non-image tile: type glyph, name, and a muted second line (file type, or
 *  the upload's progress). `glyph` overrides the type glyph (a spinner, a
 *  folder icon); `progress` draws a thin bar along the bottom edge. */
export function FileTile({ name, label, meta, glyph, progress, corner, tileRef, ...group }: {
  name: string
  /** The tile's root element, for a caller that scrolls it into view. */
  tileRef?: Ref<HTMLDivElement>
  label: string
  meta?: ReactNode
  glyph?: ReactNode
  progress?: number | null
  corner?: ReactNode
  'aria-label': string
  title: string
  'data-testid'?: string
  'data-dir-chip'?: string
}) {
  return (
    <div ref={tileRef} role="group" data-attach-tile="" {...group} className={`${FILE_TILE_BOX} max-w-[45vw]`}>
      <FileTileFace name={name} label={label} meta={meta} glyph={glyph} />
      {progress != null && <TileProgressBar progress={progress} />}
      {corner}
    </div>
  )
}

/** The box of a non-image tile. A sent message's attachment card uses it too,
 *  so a file looks the same before and after send. */
export const FILE_TILE_BOX = `${TILE_BOX} w-[168px] flex items-center gap-2.5 px-3 text-[12px] text-text`

/** The file-type glyph in its box: the one look a file has in the composer, in
 *  a sent message and in a `file_send` card. The icon and its colour come from
 *  `fileTypeIcon`, so a MIME the sender supplied wins over the extension.
 *  `glyph` replaces the type icon (a folder, an upload in flight) and draws
 *  muted. */
export function FileGlyphBox({ name, contentType, glyph, testId }: { name: string; contentType?: string | null; glyph?: ReactNode; testId?: string }) {
  const { Icon, tone, family } = fileTypeIcon(name, contentType)
  return (
    <span
      data-testid={testId}
      data-family={glyph ? undefined : family}
      className={`grid place-items-center size-10 shrink-0 rounded-md bg-bg-hover ${glyph ? 'text-muted' : tone}`}
    >
      {glyph ?? <Icon size={18} aria-hidden="true" />}
    </span>
  )
}

/** What a non-image tile shows: the type glyph, the name and the muted second
 *  line. Shared with the sent message's attachment card. */
export function FileTileFace({ name, label, meta, glyph }: { name: string; label: string; meta?: ReactNode; glyph?: ReactNode }) {
  const type = meta ?? fileTypeLabel(name)
  return (
    <>
      <FileGlyphBox name={name} glyph={glyph} />
      <span className="flex flex-col min-w-0">
        <TileLabel label={label} />
        {type ? <span className="text-[11px] leading-4 text-muted truncate">{type}</span> : null}
      </span>
    </>
  )
}

/** The thin progress bar along a tile's bottom edge, `progress` in 0..1. */
export function TileProgressBar({ progress }: { progress: number }) {
  return (
    <span aria-hidden="true" className="absolute left-2 right-2 bottom-1 h-0.5 rounded-full bg-border overflow-hidden">
      <span className="block h-full bg-accent transition-[width]" style={{ width: `${Math.round(progress * 100)}%` }} />
    </span>
  )
}
