import type { QueryClient } from '@tanstack/react-query'
import { newQueryClient } from '../api/queryClient'

/**
 * The portal's query client: the dashboard's own (`newQueryClient`, the same
 * retry and staleness policy), with the gateway-only reads the shared
 * providers make answered up front.
 *
 * `ThemeProvider` and `LanguageProvider` read the workspace's theme boot and
 * installed-theme catalog from a gateway (`/api/theme/boot`, `/api/themes`).
 * A Kiro Crew Server has neither: its look is the stock theme in
 * the visitor's own light or dark mode, kept per browser. Seeding both answers with
 * `staleTime: Infinity` keeps those providers from asking at all.
 */
export const THEME_BOOT_KEY = ['theme-boot'] as const
export const THEME_CATALOG_KEY = ['custom-themes-catalog'] as const

export function seedGatewayReads(client: QueryClient): void {
  client.setQueryData(THEME_BOOT_KEY, {})
  client.setQueryData(THEME_CATALOG_KEY, { themes: [], dataMap: new Map() })
}

export function newPortalQueryClient(): QueryClient {
  const client = newQueryClient()
  seedGatewayReads(client)
  return client
}
