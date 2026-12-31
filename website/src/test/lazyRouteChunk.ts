import { namedCeiling } from './namedCeiling'

/**
 * The wait for a page App's route table loads on demand: a `lazyPage` route
 * (shell/routes.tsx), or a `React.lazy` page behind the route's own Suspense.
 * The page, or the error card a `lazyPage` route shows when its chunk rejects,
 * mounts only after the route's `import()` settles and React commits it.
 * Whichever test opens the route first in a file waits for that import, and
 * under a loaded, concurrent run it takes longer than the 1000ms `findBy*`
 * default ("A `React.lazy` boundary races the 1000ms default" in
 * website/docs/testing.md), so a wait for such a page needs a longer
 * ceiling, and this is the shared, named one: pass it as a findBy's THIRD
 * argument (the second is matcher options), or as waitFor's options.
 */
export const LAZY_ROUTE_CHUNK = namedCeiling('LAZY_ROUTE_CHUNK', 5000)
