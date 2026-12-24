/**
 * The portal's branding on the dashboard's branding seam (`BrandingValueProvider`):
 * the product name and the stock mascot mark the server serves as the rail logo.
 * The server carries no organization branding of its own.
 */
import type { Branding } from '../hooks/useBranding'

/** The stock mascot mark the server serves, the dashboard's own rail logo. */
export const STOCK_LOGO = '/logo.png'

export function portalBranding(productName: string): Partial<Branding> {
  return { botName: productName, avatar: STOCK_LOGO }
}
