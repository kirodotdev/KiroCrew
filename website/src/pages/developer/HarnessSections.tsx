import { useRef } from 'react'
import type { ReactNode, RefObject } from 'react'
import { Trans } from 'react-i18next'
import { Check, ChevronDown, ChevronRight } from 'lucide-react'

import { SettingsCard, SettingsGroupHeader } from '../../components/settings'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuRadioGroup, DropdownMenuRadioItem,
  DropdownMenuSeparator, DropdownMenuTrigger,
} from '../../components/ui/dropdown-menu'
import { Btn } from '../../components/ui'
import { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import { i18nT } from '../../i18n/t'
import { SlackSwitchSaved } from '../settings/SlackUnsavedMark'

/** Where the default's link and menu action land. */
const SETUP_TITLE_ID = 'harness-setup-title'

export interface DefaultHarnessOption {
  id: string
  label: string
  icon: ReactNode
  /** What a person should know before they pick it. */
  note?: string
  /** Picking it opens a confirmation first. */
  asksFirst?: boolean
}

/** Move to the setup section and put the focus on its title. */
function jumpToSetup() {
  const title = document.getElementById(SETUP_TITLE_ID)
  title?.scrollIntoView({ block: 'start' })
  title?.focus({ preventScroll: true })
}

export function DefaultHarnessSection({ options, value, onChange, busy, triggerRef, saved, children }: {
  options: DefaultHarnessOption[]
  value: string
  onChange: (value: string) => void
  busy: boolean
  /** Where the confirmation gives the focus back. */
  triggerRef: RefObject<HTMLButtonElement>
  /** Set right after a pick was stored. */
  saved: boolean
  /** Warnings, under the control. */
  children?: ReactNode
}) {
  const chosen = options.find(o => o.id === value)
  // The jump waits for the menu to close, so it, not the trigger, gets the focus.
  const leaving = useRef(false)
  const layer = useMenuOpensDialog()
  const pick = (next: string) => {
    if (busy) return
    if (next !== value && options.find(o => o.id === next)?.asksFirst) layer.openLayer(() => onChange(next))
    else onChange(next)
  }
  // A menu, not a select: a select reads every row as an option, and the last row
  // here is an action. Same shape as the crew switcher (InstanceTabBar).
  const picker = (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Btn
          ref={triggerRef}
          type="button"
          aria-labelledby="default-harness-title default-harness-value"
          aria-describedby="default-harness-scope"
          busy={busy}
          className="flex w-full justify-between bg-bg-elevated px-3 py-2 text-sm hover:bg-bg-elevated focus-visible:border-accent active:scale-100"
        >
          <span id="default-harness-value" className="flex min-w-0 items-center gap-2">
            {chosen?.icon}<span className="truncate">{chosen?.label}</span>
          </span>
          <ChevronDown size={14} aria-hidden className="ml-2 shrink-0 text-muted" />
        </Btn>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        className="w-[var(--radix-dropdown-menu-trigger-width)]"
        onCloseAutoFocus={event => {
          if (layer.onCloseAutoFocus(event) || !leaving.current) return
          leaving.current = false
          event.preventDefault()
          jumpToSetup()
        }}
      >
        <DropdownMenuRadioGroup value={value} onValueChange={pick}>
          {options.map(o => (
            <DropdownMenuRadioItem
              key={o.id}
              value={o.id}
              filled
            >
              <span aria-hidden="true" className="shrink-0">{o.icon}</span>
              <span className="min-w-0 flex-1">
                <span className="block truncate leading-5">{o.label}</span>
                {o.note && <>{' '}<span className="block text-[11px] font-normal leading-4 text-muted">{o.note}</span></>}
              </span>
              {o.id === value && <Check size={13} aria-hidden className="shrink-0" />}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          data-testid="default-harness-setup-action"
          onSelect={() => { leaving.current = true }}
        >
          <span className="text-[12px] text-muted">{i18nT('pages.developer.agentBackendTab.setup_action')}</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
  return (
    <div data-testid="default-harness" className="mb-6">
      <SettingsGroupHeader
        title={<span id="default-harness-title">{i18nT('pages.developer.agentBackendTab.default_title')}</span>}
        description={
          <span id="default-harness-scope">
            <Trans
              i18nKey="pages.developer.agentBackendTab.default_scope"
              components={[
                // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label -- <Trans> puts the translated words inside
                <a
                  key="setup"
                  href={`#${SETUP_TITLE_ID}`}
                  onClick={event => { event.preventDefault(); jumpToSetup() }}
                  className="text-accent hover:underline focus-ring-accent"
                />,
              ]}
            />
          </span>
        }
      />
      <SettingsCard>
        {/* Same row as a Bot's (BotsHarnessList). */}
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <span className="min-w-0 flex-1 basis-28 break-words text-[13px] font-semibold text-text">
              {i18nT('pages.developer.agentBackendTab.default_row')}
            </span>
            {saved && <SlackSwitchSaved />}
            <div className="w-full sm:w-72">{picker}</div>
          </div>
          {children}
        </div>
      </SettingsCard>
    </div>
  )
}

/** Title of the setup section; the default section's link and menu action land here. */
export function HarnessSetupTitle() {
  return (
    <div className="mb-2 px-4">
      <h4
        id={SETUP_TITLE_ID}
        tabIndex={-1}
        className="m-0 w-fit scroll-mt-20 sm:scroll-mt-4 rounded text-base font-semibold text-text-strong focus:outline-2 focus:outline-offset-4 focus:outline-[var(--accent)]"
      >
        {i18nT('pages.developer.agentBackendTab.setup_title')}
      </h4>
      <div className="mt-0.5 text-[12px] text-muted">{i18nT('pages.developer.agentBackendTab.setup_desc')}</div>
    </div>
  )
}

/** One harness: a row that opens its detail. It chooses nothing. */
export function HarnessSetupRow({ id, label, icon, status, current, open, onToggle, describedBy, children }: {
  id: string
  label: string
  icon: ReactNode
  status: ReactNode
  /** The default harness. */
  current: boolean
  open: boolean
  onToggle: () => void
  describedBy: string
  children: ReactNode
}) {
  const detailId = `harness-setup-detail-${id}`
  return (
    <div data-testid={`harness-setup-${id}`} className="overflow-clip rounded-lg border border-border">
      <Btn
        type="button"
        // The name alone: the badge's words are in the description.
        aria-label={label}
        aria-current={current || undefined}
        aria-expanded={open}
        aria-controls={open ? detailId : undefined}
        aria-describedby={describedBy}
        onClick={onToggle}
        className="flex w-full justify-between gap-2.5 rounded-none border-0 bg-card px-3 py-2 text-left focus-visible:outline-offset-[-2px] active:scale-100"
      >
        <span className="flex shrink-0 items-center gap-2.5">
          <ChevronRight
            size={14}
            aria-hidden
            className={`shrink-0 text-muted transition-transform motion-reduce:transition-none ${open ? 'rotate-90' : ''}`}
          />
          <span className="flex shrink-0 items-center text-muted" aria-hidden="true">{icon}</span>
        </span>
        <span className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <span className="shrink-0 text-sm font-medium text-text-strong">{label}</span>
          {status}
        </span>
      </Btn>
      {open && (
        <div id={detailId} data-testid="agent-harness-detail" className="space-y-3 border-t border-border bg-card p-4">{children}</div>
      )}
    </div>
  )
}
