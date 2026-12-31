import { useEffect, useState } from 'react'
import { registerModuleStateReset, settleInThisTest } from '../lib/moduleStateReset'
import type { WidgetKitAssets } from '../lib/widgetKit'

// The kit's stylesheet and runtime are their own chunk (lib/widgetKitAssets.ts),
// loaded the first time a frame shows a fragment with the `kc` root class and then
// shared by every frame. A fragment without the class never loads it.
type LoadState = 'idle' | 'pending' | 'ready' | 'failed'
let state: LoadState = 'idle'
let assets: WidgetKitAssets | null = null
const listeners = new Set<() => void>()

function notify(): void {
  for (const listener of listeners) listener()
}

function load(): void {
  if (state === 'pending' || state === 'ready') return
  state = 'pending'
  notify()
  settleInThisTest(import('../lib/widgetKitAssets')).then(module => {
    assets = module.WIDGET_KIT_ASSETS
    state = 'ready'
    notify()
  }).catch(() => {
    // A failed load draws the fragment without the kit; another mount can retry.
    state = 'failed'
    notify()
  })
}

/** Test seam: the kit chunk is not loaded, as at page load. */
function __resetWidgetKitForTests(): void {
  state = 'idle'
  assets = null
  listeners.clear()
}
registerModuleStateReset(__resetWidgetKitForTests)

type KitResult = { ready: boolean; kit?: WidgetKitAssets }

/** Whether a frame for a fragment that does (`needed`) or does not use the kit
 *  can be built yet, and the kit to build it with. A fragment without the kit is
 *  ready at once. A failed load is ready without the kit. */
export function useWidgetKit(needed: boolean): KitResult {
  const [result, setResult] = useState<KitResult>({ ready: false })
  useEffect(() => {
    if (!needed) return
    const settle = () => {
      if (state !== 'ready' && state !== 'failed') return
      const settled = assets ? { ready: true, kit: assets } : { ready: true }
      // A later retry must neither hide nor rebuild a frame already shown.
      setResult(previous => previous.ready ? previous : settled)
    }
    listeners.add(settle)
    load()
    settle()
    return () => { listeners.delete(settle) }
  }, [needed])
  return needed ? result : READY_WITHOUT_KIT
}

const READY_WITHOUT_KIT: KitResult = { ready: true }
