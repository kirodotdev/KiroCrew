/**
 * The crew switcher's two window-level actions, Add remote crew and Settings
 * (#41685), and the `+` button the top bar shows before any remote crew exists.
 *
 * Both actions open the Remote Crews window (remoteCrewsWindow.tsx) over the crew
 * on screen. Inside a remote crew's pane the window is the HOST's, so the pane's
 * switcher passes `onAction` to relay the request up instead.
 */
import { useState } from 'react'
import { Check, Plus, Settings2 } from 'lucide-react'
import { useLabelTip } from './InstantTip'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from './ui/dropdown-menu'
import { openRemoteCrewsWindow } from './remoteCrewsWindowStore'
import { i18nT } from '../i18n/t'
import { useBranding } from '../hooks/useBranding'

/** `add`: open on Add a Crew. Otherwise open on the crew list. */
export type CrewAction = (add: boolean) => void

/** The menu's last group: below every crew, behind a separator. */
export function CrewMenuActions({ onAction = openRemoteCrewsWindow }: { onAction?: CrewAction }) {
  return (
    <>
      <DropdownMenuSeparator />
      <DropdownMenuItem data-testid="crew-add-remote" onSelect={() => onAction(true)}>
        <Plus className="lucide-inline shrink-0 text-muted" aria-hidden />
        <span className="flex-1 min-w-0">{i18nT('components.instanceTabBar.add_remote_crew')}</span>
      </DropdownMenuItem>
      <DropdownMenuItem data-testid="crew-settings" onSelect={() => onAction(false)}>
        <Settings2 className="lucide-inline shrink-0 text-muted" aria-hidden />
        <span className="flex-1 min-w-0">{i18nT('components.instanceTabBar.crew_settings')}</span>
      </DropdownMenuItem>
    </>
  )
}

/**
 * Before any remote crew exists the bar is just this `+`: Local, then the two
 * actions. Desktop widths only; on a phone the empty header cell stays empty.
 */
export function CrewAddButton() {
  const label = i18nT('components.instanceTabBar.add_remote_crew')
  // Only the hub draws this button (a pane always has a crew to switch to), so
  // its own branding names the computer this row stands for.
  const localName = useBranding().localName.trim()
  // It sits in the desktop window's drag band, where a native `title` never
  // paints, so the hint is drawn in the page, and gives way to the open menu.
  const tip = useLabelTip(label)
  const [open, setOpen] = useState(false)
  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          {...tip.handlers}
          aria-label={label}
          data-testid="crew-switcher-add"
          className="relative hidden md:flex items-center justify-center h-6 w-6 shrink-0 rounded-md border border-border text-muted transition-colors hover:bg-bg-hover hover:text-text focus-ring"
        >
          <Plus className="lucide-inline shrink-0" aria-hidden />
          {open ? null : tip.bubble}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        aria-label={i18nT('components.instanceTabBar.instances')}
        // The switcher menu's cap (InstanceTabBar.tsx): a row that reads the
        // user's label, up to 50 characters, wraps instead of widening the menu
        // past the viewport.
        className={localName ? 'max-w-[min(340px,calc(100vw-16px))]' : undefined}
      >
        <DropdownMenuItem aria-current="page" title={localName || undefined}>
          <Check className="lucide-inline shrink-0 text-accent" aria-hidden />
          {/* Wraps over as many lines as it needs, as the switcher's Local row
              does: the label is shown whole. */}
          <span data-testid="switcher-row-name" className="flex-1 min-w-0 [overflow-wrap:anywhere]">{localName || i18nT('components.instanceTabBar.local')}</span>
        </DropdownMenuItem>
        <CrewMenuActions />
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
