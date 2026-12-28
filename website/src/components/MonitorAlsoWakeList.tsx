import type { AlsoWakeExtra } from '../monitoring/automation'
import { fmtDateTimeNumeric } from '../i18n/format'
import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'

const STATE_KEYS: Record<string, string> = {
  open: 'components.sessionAutomationPopover.also_wake_states.open',
  merged: 'components.sessionAutomationPopover.also_wake_states.merged',
  closed: 'components.sessionAutomationPopover.also_wake_states.closed',
  unreadable: 'components.sessionAutomationPopover.also_wake_states.unreadable',
}

/** A watch's extra pull requests, listed under its target with each one's state.
 *  Display only: the panel offers no control for an extra. */
export default function MonitorAlsoWakeList({ extras, stopped }: {
  extras: AlsoWakeExtra[]
  stopped: boolean
}) {
  return (
    <div className="text-[11px]" data-testid="monitor-also-wake">
      <div className="text-muted">{i18nT('components.sessionAutomationPopover.also_wakes_on')}</div>
      <ul className="mt-0.5 space-y-1">
        {extras.map(extra => {
          const ended = extra.state !== 'open'
          return (
            <li key={extra.target} className="min-w-0">
              <div className="truncate text-muted" translate="no">{extra.target}</div>
              <div className="flex flex-wrap gap-x-2 text-text">
                <div>
                  {/* No hand-off: navigating away would discard the unsaved monitor draft in this popover. */}
                  {extra.state === 'unreadable' ? (
                    <ErrorNotice
                      variant="inline"
                      impact="partial"
                      message={i18nT(STATE_KEYS.unreadable)}
                      testId="monitor-also-wake-unreadable"
                    />
                  ) : ended || !stopped
                    ? i18nT(STATE_KEYS[extra.state] ?? STATE_KEYS.open)
                    : i18nT('components.sessionAutomationPopover.also_wake_states.stopped')}
                  {ended && extra.at > 0 ? (
                    <>
                      {' '}
                      <time
                        className="text-muted"
                        dateTime={new Date(extra.at * 1000).toISOString()}
                        data-i18n-opaque
                      >
                        {fmtDateTimeNumeric(extra.at)}
                      </time>
                    </>
                  ) : null}
                </div>
                {stopped && ended && !extra.wakeClaimed ? (
                  <div className="text-warn">
                    {i18nT('components.sessionAutomationPopover.also_wake_not_delivered')}
                  </div>
                ) : null}
              </div>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
