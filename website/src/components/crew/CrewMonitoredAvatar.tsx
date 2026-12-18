import CrewStateAvatar, { type CrewStateAvatarProps } from '../CrewStateAvatar'
import { isAutomationActive, type AutomationRecord } from '../../monitoring/automation'
import { useCrewStatusDot } from '../../hooks/useCrewStatusDot'
import CrewLoopIndicator from './CrewLoopIndicator'
import CrewStatusDot from './CrewStatusDot'

export interface CrewMonitoredAvatarProps extends CrewStateAvatarProps {
  /** The normalized record for this avatar's slot. Null means no proven monitor. */
  automation?: AutomationRecord | null
  /** On watch by another route than the slot's monitor: the crewmate's
   *  heartbeat is on, so it will act again without being asked. ORed with the
   *  record, so a host that already resolved the one reading its filters
   *  count (`MemberSignals.patrolling`) can hand it in whole. */
  watch?: boolean
  /** The surface the avatar sits on, for the status dot's cut-out border:
   *  the page (`bg`, the default) or a popover (`bg-elevated`). */
  surface?: 'page' | 'elevated'
  indicatorTestId?: string
}

/**
 * One avatar surface for crewmates that may be on watch.
 *
 * The reaction face and the on-watch ring stay separate visual states, but every
 * roster, header, Profile, and face-flight surface gets both from this component.
 * `isAutomationActive` is the one fail-closed state predicate.
 *
 * Settings > Display can swap the moving on-watch ring for one still status dot
 * (`useCrewStatusDot`), so the choice reaches all four surfaces from here.
 */
export default function CrewMonitoredAvatar({
  automation,
  watch = false,
  surface = 'page',
  indicatorTestId,
  ...avatarProps
}: CrewMonitoredAvatarProps) {
  const monitorActive = isAutomationActive(automation) || watch
  const [statusDot] = useCrewStatusDot()
  return (
    <span
      className="relative inline-flex shrink-0 rounded-full"
      data-monitor-active={monitorActive ? 'true' : 'false'}
    >
      <CrewStateAvatar
        {...avatarProps}
        overlay={statusDot
          ? (face) => (
              <CrewStatusDot
                face={face}
                onWatch={monitorActive}
                slotKey={avatarProps.slotKey}
                size={avatarProps.size ?? 40}
                surface={surface}
                testId={indicatorTestId ? `${indicatorTestId}-status-dot` : undefined}
              />
            )
          : undefined}
      />
      {!statusDot && <CrewLoopIndicator on={monitorActive} testId={indicatorTestId} />}
    </span>
  )
}
