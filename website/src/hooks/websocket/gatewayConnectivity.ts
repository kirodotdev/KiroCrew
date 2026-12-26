/** The store's connection flag and its context-free mirror, moved together
 *  or not at all.
 *
 *  `dashboardSlice.connected` drives store-connected UI; the seam in
 *  `utils/errorReport` drives AskAgentButton, which must stay mountable
 *  outside the Provider (ErrorBoundary fallbacks) and so cannot read the
 *  store. App embeds' push channel (`utils/appSlotPush.ts`) follows the same flag.
 *  A socket site that set one without the other would split the two
 *  truths, so these helpers are the only sanctioned way for the socket layer
 *  to move the flag (`test/gatewayConnectedPairing.test.ts` pins that). */
import type { AppDispatch } from '../../store'
import { sseConnected, sseDisconnected, sseSlotsPartial, type OfflineCause } from '../../store/dashboardSlice'
import { setGatewayConnected } from '../../utils/errorReport'
import { setAppSlotPushConnected } from '../../utils/appSlotPush'
import { isLookPreviewFrame } from '../../utils/lookPreview'

export function markGatewayConnected(dispatch: AppDispatch): void {
  dispatch(sseConnected())
  // The look-preview frame drops every socket frame (`useWebSocket`), so its
  // fixture list is the whole list: no socket list is coming to confirm it.
  if (isLookPreviewFrame()) dispatch(sseSlotsPartial(false))
  setGatewayConnected(true)
  setAppSlotPushConnected(true)
}

export function markGatewayDisconnected(dispatch: AppDispatch, cause?: OfflineCause): void {
  dispatch(sseDisconnected(cause))
  setGatewayConnected(false)
  setAppSlotPushConnected(false)
}
