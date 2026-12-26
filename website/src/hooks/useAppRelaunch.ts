import { useMutation } from '@tanstack/react-query'

/**
 * The desktop app's plain quit and relaunch (`window.updateAPI.relaunch`, the
 * `update:relaunch` channel), the one way the dashboard restarts the app. Shared
 * by every surface that offers it: Restart now once an update is armed (its quit
 * applies the update), and the Permissions card's restart for a Screen Recording
 * grant, which macOS applies only to an app started after it.
 *
 * The main process answers only the local dashboard. The mutation rejects on a
 * refusal (`{ ok: false }`), a failed call, and a shell without the call, so each
 * surface can say the restart did not run. A success means the app is quitting.
 */
export function useAppRelaunch() {
  return useMutation({
    mutationFn: async () => {
      const relaunch = window.updateAPI?.relaunch
      if (typeof relaunch !== 'function') throw new Error('relaunch is unavailable')
      const result = await relaunch()
      if (result && result.ok === false) throw new Error(result.error || 'relaunch refused')
      return result
    },
  })
}
