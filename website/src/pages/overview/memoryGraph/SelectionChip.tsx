import { X } from 'lucide-react'
import type { ReactNode } from 'react'
import { IconButton } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { THUMB } from './GraphViewControls'

/**
 * The selection's count chip: the count and its two actions in one group that
 * wraps on a narrow canvas, and the close ("Clear selection") in its own region
 * behind a thin divider at the chip's right end, so the actions group keeps two
 * buttons (`max-two-buttons-per-row`). The divider runs the chip's height and
 * the close stays at its top when the actions wrap. On a touch screen the close
 * is a 44 px target (no empty canvas may be left to tap); with a mouse it keeps its size.
 */
export function SelectionChip({ touch, onClear, children }: { touch: boolean; onClear: () => void; children: ReactNode }) {
  return <div role="status" className="pointer-events-auto flex max-w-full items-start rounded-lg border border-border bg-card text-[13px] text-text shadow-sm">
    <div data-testid="memory-graph-selection-actions" className="flex min-w-0 flex-wrap items-center gap-2 px-3 py-1.5">{children}</div>
    <div className={`flex shrink-0 self-stretch items-start border-l border-border ${touch ? '' : 'px-1 py-1.5'}`}>
      <IconButton aria-label={i18nT('memoryEditing.clear_selection')} onClick={onClear} className={touch ? THUMB : 'my-1'}><X size={16} aria-hidden="true" /></IconButton>
    </div>
  </div>
}
