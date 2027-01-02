/**
 * The change card's dynamic entry (`unpromptedChunkLoads`). `ChangeCard` shares a
 * chunk with the pages that import it statically, and a shared chunk's exports
 * are renamed in a build, so a Try Again that imports the failed chunk's URL again
 * (`freshChunkImport`) would find no `default`. This module gets a chunk of its own
 * that exports `default` by that name.
 */
export { default } from './ChangeCard'
