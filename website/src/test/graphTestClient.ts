import { QueryClient } from '@tanstack/react-query'

/** The graph tab's tests' query client, with a signed-in person answered: the
 *  graph looks at, reads and stores nothing until it knows who is signed in. */
export function graphClient(queries: { staleTime?: number } = {}, user = 'u1'): QueryClient {
  // Kept as the refresh scheduler keeps it in the app (gcTime Infinity): the graph's read adds no observer.
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, ...queries } } })
  client.setQueryData(['auth-me'], { user_id: user })
  return client
}
