// The widget kit's stylesheet and runtime text (see lib/widgetKit.ts). Its own
// chunk: hooks/useWidgetKit.ts imports it on demand, the first time a frame
// shows a fragment with the `kc` root class.
import css from './widgetKit.css?raw'
import runtime from './widgetKitRuntime.js?raw'
import type { WidgetKitAssets } from './widgetKit'

export const WIDGET_KIT_ASSETS: WidgetKitAssets = { css, runtime }
