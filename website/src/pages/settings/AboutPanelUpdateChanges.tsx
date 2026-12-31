import { useId, useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ExternalLink, RefreshCw } from 'lucide-react'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import { i18nT } from '../../i18n/t'
import { api } from '../../api/client'
import { baseRelease } from '../../utils/releaseVersion'
import { archiveNotes, changeEntries, notesSince, type ArchiveRelease } from './updateChanges'

/** How many changes the list names before it folds the rest into a count. */
export const UPDATE_CHANGES_SHOWN = 5

const REPO_URL = 'https://github.com/kirodotdev/KiroCrew'
const RELEASES_URL = `${REPO_URL}/releases`

/**
 * "What you'd get": the changes an available update brings, under its Update
 * control in About > Updates.
 *
 * `notes` is the changelog text the update itself carries (see updateChanges.ts);
 * when it carries none, this install's release list supplies the update's
 * sections if it has them (`archiveNotes`). Notes with no bullet or bold lead to
 * count are still shown, under a title with no count. A feed-installed gateway's check carries none, so an empty `notes`
 * is a small "Release notes" link to the release on GitHub, rather than a claim
 * that the update changes nothing. A git checkout's check carries them, but
 * the update can be known from the background check alone: `onLoad` is that
 * case, and offers to run the check that brings them; `checked` says that check
 * ran and found no changelog lines.
 */
export function AboutPanelUpdateChanges({ notes: carried, version, runningVersion, bytesAreStable = false, desktopLts = false, sinceBuild: carriedSinceBuild = false, checked = false, onLoad, loading = false }: {
  notes: string
  version: string
  /** Desktop build and lane membership; absent for gateway-relative archive notes. */
  runningVersion?: string
  bytesAreStable?: boolean
  /**
   * A desktop update on the LTS line (its updater follows `lts`). The desktop's
   * own line, not the gateway's: an open-source app can talk to an LTS gateway.
   */
  desktopLts?: boolean
  /**
   * The notes span every release since the running build (a checkout's
   * `CHANGELOG.md` diff). False for notes that are one release's section only,
   * such as the desktop feed's.
   */
  sinceBuild?: boolean
  /** The source that carries this update's changelog lines was read, so empty notes mean none were written. */
  checked?: boolean
  /** Runs the check that returns this update's notes; absent once it has run. */
  onLoad?: () => void
  loading?: boolean
}) {
  // An update that carries no notes falls back to this install's own release
  // list (the query the release notes section below already holds), which
  // covers a changelog that got ahead of the running build.
  const carries = carried.trim() !== ''
  const { data: archive } = useQuery({
    queryKey: ['releases'],
    queryFn: () => api.releases() as Promise<{ releases: ArchiveRelease[]; edition?: 'oss' | 'lts' }>,
    enabled: !carries,
  })
  const fallback = useMemo(() => {
    const notes = carries ? '' : archiveNotes(archive?.releases, version, runningVersion === undefined)
    return runningVersion === undefined ? { notes, sinceBuild: true } : notesSince(notes, runningVersion, bytesAreStable)
  }, [carries, archive, version, runningVersion, bytesAreStable])
  const notes = carries ? carried : fallback.notes
  const sinceBuild = carries ? carriedSinceBuild : fallback.sinceBuild
  const entries = useMemo(() => changeEntries(notes), [notes])
  const titleId = useId()
  const hasNotes = notes.trim() !== ''
  // Only a bare release has a tag; a nightly stamp has none. A fourth number is
  // a repackaged build of that release (`0.14.1.1` ships 0.14.1), and the tag
  // names the release alone.
  // An LTS version is tagged `lts-v<version>` with no GitHub release, and the
  // `v<version>` of the same number is an open-source release, not this update.
  const release = /^[0-9]+(\.[0-9]+)*$/.test(version) ? baseRelease(version) : null
  // A gateway update is on the gateway's line, which its release list names.
  const ltsLine = runningVersion === undefined ? archive?.edition === 'lts' : desktopLts
  const releaseUrl = ltsLine
    ? release ? `${REPO_URL}/commits/lts-v${release}` : `${REPO_URL}/tags`
    : release ? `${RELEASES_URL}/tag/v${release}` : RELEASES_URL
  if (!hasNotes && onLoad) {
    return (
      <button
        type="button"
        onClick={onLoad}
        disabled={loading}
        data-testid="update-changes-load"
        className="self-start text-[12px] text-accent hover:underline inline-flex items-center gap-1.5 bg-transparent border-none p-0 cursor-pointer disabled:cursor-default disabled:opacity-60"
      >
        {loading && <RefreshCw size={12} className="lucide-inline animate-spin" aria-hidden />}
        {i18nT('pages.settings.aboutPanel.what_you_d_get_load')}
      </button>
    )
  }
  if (!hasNotes && checked) {
    return (
      <p className="text-[12px] text-muted" data-testid="update-changes-none">
        {i18nT('pages.settings.aboutPanel.what_you_d_get_none')}
      </p>
    )
  }
  if (!hasNotes) {
    return (
      <a
        href={releaseUrl}
        target="_blank"
        rel="noreferrer noopener"
        data-testid="update-changes-empty"
        className="self-start text-[12px] text-accent hover:underline inline-flex items-center gap-1"
      >
        {i18nT('pages.settings.aboutPanel.update_check_image_release_notes')}
        <ExternalLink size={11} className="lucide-inline" aria-hidden />
      </a>
    )
  }
  const hidden = entries.length - UPDATE_CHANGES_SHOWN
  // Prose with nothing to count keeps its title, minus the count.
  const title = entries.length === 0
    ? sinceBuild
      ? i18nT('pages.settings.aboutPanel.what_you_d_get_plain')
      : i18nT('pages.settings.aboutPanel.what_you_d_get_in_version_plain', { version })
    : sinceBuild
      ? i18nT('pages.settings.aboutPanel.what_you_d_get', { count: entries.length })
      : i18nT('pages.settings.aboutPanel.what_you_d_get_in_version', { count: entries.length, version })
  return (
    <section className="flex flex-col gap-1.5" aria-labelledby={titleId} data-testid="update-changes">
      <span id={titleId} className="text-[12px] font-medium text-text">{title}</span>
      {entries.length > 0 && (
        <ul className="list-disc list-inside text-[12px] text-text flex flex-col gap-0.5" data-testid="update-changes-list">
          {entries.slice(0, UPDATE_CHANGES_SHOWN).map((entry, i) => (
            // Index in the key: two changes may share a lead ("Settings").
            <li key={`${i}-${entry}`} className="truncate">{entry}</li>
          ))}
        </ul>
      )}
      {hidden > 0 && (
        <span className="text-[12px] text-muted" data-testid="update-changes-more">
          {i18nT('pages.settings.aboutPanel.what_you_d_get_more', { count: hidden })}
        </span>
      )}
      <details className="text-[12px]">
        <summary className="cursor-pointer text-accent hover:underline w-fit">
          {i18nT('pages.settings.aboutPanel.what_you_d_get_read_all')}
        </summary>
        <div className="mt-2 p-2.5 bg-card rounded-md border border-border max-h-60 overflow-y-auto text-text">
          <MarkdownRenderer content={notes} />
        </div>
      </details>
    </section>
  )
}
