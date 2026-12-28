/**
 * Loads every part the app shell (`<App />`) mounts lazily on its main-window routes.
 *
 * The first test of a file that mounts the shell starts these loads. A cold one can outlast
 * that test's last wait: the part then mounts outside act(), after the checks it should be
 * part of, or in a later test. So a file that mounts the shell calls this twice, once before
 * its first mount and once after each:
 *
 *     vi.mock('../components/StartupModules', () => ({ default: () => null }))
 *     beforeAll(async () => { await loadShellParts() }, 30_000)
 *
 *     render(<App />)
 *     await act(async () => { await loadShellParts() })
 *
 * The first call takes the cold load; after it a part resolves within a few ticks, and the
 * second call waits for those. `StartupModules` runs installed apps' startup code. Stub it in
 * a file with no such app: it would draw nothing, and the app SDK it imports takes longer to
 * load than all the other parts together.
 */
export const loadShellParts = (): Promise<unknown> => Promise.all([
  import('../components/remoteCrewsWindow'),
  import('../components/TeamCrewsGroup'),
  import('../components/UpdatePill'),
  import('../components/KiroCliRemovedNotice'),
  import('../components/KiroSignInNotice'),
  import('../components/KasEngineNotice'),
  import('../components/YoloMigrationNotice'),
  import('../components/ExternalOpenFailedNotice'),
  import('../components/StartupModules'),
  import('../guide/GuideLayer'),
  import('../linkPreview/LinkPreviewLayer'),
  import('../messageActions/MessageActionLayer'),
  import('../linkOpen/LinkOpenLayer'),
  import('../selectionActions/SelectionActionLayer'),
])
