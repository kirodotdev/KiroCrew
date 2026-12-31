import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import type { ComputerUseSetupAction, ComputerUseSetupDoc } from '../api/client'

/** One cache entry for the setup document, shared by the Settings status card
 *  and the setup dialog, so an action taken in one shows in the other. */
export const COMPUTER_USE_SETUP_QK = ['computer-use-setup'] as const

/** Read the setup document. `refetchInterval` is the caller's bounded poll; the
 *  status card passes one only while the private desktop moves on its own. */
export function useComputerUseSetupQuery(options: {
  enabled?: boolean
  refetchInterval?: (doc: ComputerUseSetupDoc | undefined) => number | false
} = {}) {
  const { enabled = true, refetchInterval } = options
  return useQuery<ComputerUseSetupDoc>({
    queryKey: COMPUTER_USE_SETUP_QK,
    queryFn: api.getComputerUseSetup,
    enabled,
    refetchInterval: refetchInterval ? q => refetchInterval(q.state.data) : false,
    // The driver can fail after a read, so a cached document is never fresh:
    // opening the dialog or mounting the card re-reads it.
    staleTime: 0,
    // A failed read is shown with its own Check again; an automatic retry storm
    // against a wedged driver would only delay that.
    retry: false,
  })
}

/** Run one setup action. The answer is the document the action left behind, and
 *  it replaces the cached one directly, so the view moves without a second read.
 *  A read still in flight is dropped first, so an older document cannot land
 *  after the action's answer. */
export function useComputerUseSetupAction() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (action: ComputerUseSetupAction) => api.runComputerUseSetupAction(action),
    onSuccess: async doc => {
      await qc.cancelQueries({ queryKey: COMPUTER_USE_SETUP_QK })
      qc.setQueryData<ComputerUseSetupDoc>(COMPUTER_USE_SETUP_QK, doc)
    },
  })
}
