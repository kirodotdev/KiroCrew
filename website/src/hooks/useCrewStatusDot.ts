import { usePersistedBool } from './usePersistedBool'

/**
 * localStorage key for Settings > Display's Bot status mark: absent or `'0'`
 * is the orbiting dot every user has today, `'1'` the still coloured dot.
 * A per-browser view preference like the top bar search switch beside it, so
 * it needs no gateway round trip and a fresh install keeps today's look.
 */
export const CREW_STATUS_DOT_KEY = 'mc-crew-status-dot'

/**
 * Whether Bot avatars show the still status dot instead of the orbit. Every
 * mounted reader live-syncs through `usePersistedBool`, so flipping the
 * setting redraws all four `CrewMonitoredAvatar` surfaces without a reload.
 */
export function useCrewStatusDot() {
  return usePersistedBool(CREW_STATUS_DOT_KEY, false)
}
