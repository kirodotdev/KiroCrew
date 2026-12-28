import { namedCeiling } from './namedCeiling'

/**
 * The wait for anything rendered behind `PierreWorkspaceTree`'s `React.lazy`
 * boundary over the `@pierre/trees` chunk (src/pierre/tree.tsx). Whichever test
 * mounts the tree first in a file waits for that dynamic import, which takes
 * seconds under a loaded, concurrent run, so every wait for the tree carries it.
 */
export const TREES_CHUNK_LOAD = namedCeiling('TREES_CHUNK_LOAD', 10000)
