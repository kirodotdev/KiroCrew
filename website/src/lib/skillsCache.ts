import type { QueryClient } from '@tanstack/react-query'

const SKILLS_CACHE_STALE_MS = 5 * 60 * 1000

export function skillsCacheStaleTime(project: string | undefined): number {
  // Without project identity the query key cannot observe a same-slot project
  // switch. Make every reopen revalidate instead of serving another project's
  // still-fresh catalog.
  return project === undefined ? 0 : SKILLS_CACHE_STALE_MS
}

/** Marks the page's skill lists stale when apps change, because an app's skills come and go with it
 *  and an open chat keeps its `$` list for minutes. `mc:apps-changed`: an app was switched, removed
 *  or untrusted here, or we reconnected. `mc:app-reload`: its files changed. Returns the detach. */
export function attachSkillListRefresh(queryClient: QueryClient): () => void {
  const staleSkills = () => queryClient.invalidateQueries({ queryKey: ['skills'] }, { cancelRefetch: false })
  // A read in flight may bring the list from before the change, so the lists turn stale again
  // when it lands. It is not cancelled: that would fail a palette search waiting for it.
  // Only the page's copy is handled here. The gateway lets simultaneous reads share one scan,
  // so an answer may still come from a scan begun before the change: that is left as it is,
  // because the gateway's own list is not part of this.
  const onAppsChanged = () => {
    for (const read of queryClient.getQueryCache().findAll({ queryKey: ['skills'], fetchStatus: 'fetching' })) {
      void read.promise?.then(staleSkills, staleSkills)
    }
    void staleSkills()
  }
  window.addEventListener('mc:apps-changed', onAppsChanged)
  window.addEventListener('mc:app-reload', onAppsChanged)
  return () => {
    window.removeEventListener('mc:apps-changed', onAppsChanged)
    window.removeEventListener('mc:app-reload', onAppsChanged)
  }
}
