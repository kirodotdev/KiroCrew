/** One way to write a value a person just set for a chat (colour, title, folder, pin, mute).
 *
 *  The row shows it at once, and `store/dashboard/slotPicks.ts` keeps it there until a list
 *  of the server carries it or the server refuses it. */
import { useMutation } from '@tanstack/react-query'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { useAppDispatch, useAppStore } from '../store'
import { pickSlot, slotPickAnswered, slotPickRefused } from '../store/dashboardSlice'
import { isSuperseded, type SlotValue } from '../store/dashboard/slotPicks'
import type { ChatSlot } from '../types'

export interface SlotPickWrite {
  key: string
  /** The fields the row shows at once. */
  patch: SlotValue
  send: () => Promise<unknown>
  /** Both are heard only from the newest write of a value: what came of an older one says
   *  nothing about what the row shows. They still run after the caller unmounted. */
  onSaved?: () => void
  onRefused?: (err: unknown) => void
}

let lastId = 0
/** The last request for each value of each chat, while it waits or is on its way. */
const tails = new Map<string, Promise<unknown>>()
registerModuleStateReset(() => { tails.clear() })

const chainOf = ({ key, patch }: SlotPickWrite): string => `${Object.keys(patch)}:${key}`

/** The writes of one value go out one at a time, in the order they were made, so the server
 *  keeps the last one. */
function sendInOrder(write: SlotPickWrite): Promise<unknown> {
  const chain = chainOf(write)
  const request = (tails.get(chain) ?? Promise.resolve()).catch(() => undefined).then(write.send)
  tails.set(chain, request)
  return request.finally(() => { if (tails.get(chain) === request) tails.delete(chain) })
}

/** Resolves once every write of *field* sent so far is answered, whatever the answer. */
export function slotWritesSettled(field: keyof ChatSlot): Promise<void> {
  const sent = [...tails].filter(([chain]) => chain.slice(0, chain.indexOf(':')).split(',').includes(field))
  return Promise.allSettled(sent.map(([, request]) => request)).then(() => undefined)
}

/** *patch* as the server stored it: an answer repeats the fields it wrote. */
const stored = (patch: SlotValue, answer: unknown): SlotValue =>
  ({ ...patch, ...Object.fromEntries(Object.entries(answer ?? {}).filter(([field]) => field in patch)) })

export function useSlotPick() {
  const dispatch = useAppDispatch()
  const store = useAppStore()
  return useMutation({
    // 'always', not the default 'online': the gateway is often local, and an offline browser
    // would pause the write and leave its value on the row, neither taken nor refused.
    networkMode: 'always',
    mutationFn: sendInOrder,
    onMutate: ({ key, patch }: SlotPickWrite) => {
      lastId += 1
      dispatch(pickSlot({ key, id: lastId, patch }))
      return lastId
    },
    onSuccess: (answer, { key, patch, onSaved }, id) => {
      const superseded = isSuperseded(store.getState().dashboard, key, patch, id)
      dispatch(slotPickAnswered({ key, id, value: stored(patch, answer) }))
      if (!superseded) onSaved?.()
    },
    onError: (err, { key, patch, onRefused }, id) => {
      const superseded = isSuperseded(store.getState().dashboard, key, patch, id)
      if (id !== undefined) dispatch(slotPickRefused({ key, id }))
      if (!superseded) onRefused?.(err)
    },
  })
}
