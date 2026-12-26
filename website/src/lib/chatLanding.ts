/** The bare address opens the chat page. */
import { appPathname, withBase } from './basePath'

/**
 * Put the chat page's address in place of a bare `/`, query and hash kept, before the router
 * mounts. The router redirects there too, but as a low-priority change after its first render,
 * which draws the shell with no page in it first.
 */
export function openChatAtRoot(): void {
  if (appPathname() !== '/') return
  const { search, hash } = window.location
  try {
    window.history.replaceState(window.history.state, '', withBase('/chat') + search + hash)
  } catch {
    /* the router's own redirect still lands there */
  }
}
