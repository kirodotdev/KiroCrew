import { useQuery } from '@tanstack/react-query'
import { fetchDashboardConfig } from '../api/dashboardConfigQuery'
import { failedWithNoData } from '../api/queryState'
import { useHeldReadError } from '../utils/queryReadFailed'
import { isMacPlatform } from './useKeyboardShortcuts'
import { useKeyboardLayout } from './useNavShortcutHint'
import { typesLetter } from './useTipShortcutCaps'

/**
 * The split-view shortcut: ⌘D on a Mac, Ctrl+D or ⌘D elsewhere, with no Shift
 * or Alt. On a Mac, Ctrl+D is a text field's delete-forward key, so it never
 * splits there. Both the single-chat listener and the grid read this one test.
 */
export function isSplitChord(e: KeyboardEvent): boolean {
  const primary = isMacPlatform() ? e.metaKey : e.metaKey || e.ctrlKey
  return primary && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'd'
}

/**
 * Whether the chord does something here: Split View is on in Settings, read as the
 * chat page reads it, and a key of the user's layout types D. The shortcuts
 * reference leaves the row out otherwise. `unread`: it is left out only because the
 * setting could not be read. The caller says so and offers `query`'s refetch.
 */
export function useSplitChordWorks() {
  const typesD = typesLetter(useKeyboardLayout(), 'd')
  const query = useQuery<{ session_grid?: boolean }>({ queryKey: ['dashboardConfig'], queryFn: fetchDashboardConfig, staleTime: 30_000 })
  return { works: typesD && query.data?.session_grid === true, unread: typesD && failedWithNoData(query), query, error: useHeldReadError(query).error }
}
