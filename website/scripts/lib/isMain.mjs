import { realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

/**
 * True when the module at `metaUrl` (its `import.meta.url`) is the program Node
 * was started with, rather than an import.
 *
 * Both sides are real paths. Node resolves symlinks when it loads the main module
 * but leaves `argv[1]` as typed, so comparing them unresolved makes a script
 * reached through a symlinked directory exit 0 having done nothing.
 */
export function isMain(metaUrl) {
  // `node -e '…' <arg>` puts an argument in argv[1], not a program path, and Node
  // sets `_eval` there. `import.meta.main` needs a newer Node than `engines` asks for.
  if (!process.argv[1] || process._eval !== undefined) return false
  let entry
  try {
    entry = realpathSync(process.argv[1])
  } catch {
    // The program is not a file, or is gone.
    return false
  }
  return entry === realpathSync(fileURLToPath(metaUrl))
}
