import { QueryClient } from '@tanstack/react-query'

/** The graph tab's tests' query client: no retries, so a refused read shows at once. */
export function graphClient(queries: { staleTime?: number } = {}): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: false, ...queries } } })
}
