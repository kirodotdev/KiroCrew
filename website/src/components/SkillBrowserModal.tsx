/**
 * SkillBrowserModal — multi-provider skill discovery and installation.
 *
 * Opened by the "Add Skill" button on the Skills page. Searches across
 * all configured providers (skills.sh) and displays results
 * in a two-pane layout: results list (left) + detail preview (right).
 * Keyboard-first: arrow keys move the selection, Enter installs.
 */
import { useState, useCallback, useRef, useEffect, useMemo, useId } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Download, Check, ExternalLink, Loader2, RefreshCw, FileText, AlertTriangle, ArrowLeft } from 'lucide-react'
import { api, ApiError } from '../api/client'
import { apiErrorCode, apiErrorField } from '../api/apiError'
import Modal from './Modal'
import ErrorNotice from './ErrorNotice'
import { errMessage } from '../utils/thunkError'
import { Btn } from './ui'
import MarkdownRenderer from './MarkdownRenderer'
import { safeHttpUrl } from '../lib/safeUrl'
import { DiscoverySearchBar, DiscoveryStates, providerFailureLines } from './DiscoverySearchBar'
import { SkillMetaStrip } from './SkillDirectoryBrowser'
import { parseFrontmatter } from './SkillForm'
import type { DiscoveredSkill } from '../types'

import { i18nT } from '../i18n/t'
import { fmtCompact } from '../i18n/format'
import { useImeGuard } from '../hooks/useImeGuard'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { useIsMobile } from '../hooks/useIsMobile'
import { MORE_BELOW_MASK } from './ModelEffortDropdown'
interface Props {
  open: boolean
  onClose: () => void
}

/** Compact human format for install counts: 557834 -> "557.8K" in en, "55.8万"
 *  in zh — the threshold and suffix are the locale's, via `fmtCompact`. */
export function formatInstalls(n: number): string {
  return fmtCompact(n)
}

/** Per-skill install lifecycle for UI feedback. */
type InstallPhase =
  | { step: 'installing' }
  /** `reinstalled`: the Reinstall button replaced an installed copy. `earlierKey`: the
   *  earlier-key folder an overwrite left in place beside the new copy, or ''. */
  | { step: 'done'; fileCount: number; kind: string; reinstalled: boolean; earlierKey: string }
  | { step: 'conflict'; key: string }
  | { step: 'error'; message: string }

export default function SkillBrowserModal({ open, onClose }: Props) {
  const ime = useImeGuard()
  const queryClient = useQueryClient()
  const [query, setQuery] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  // Install lifecycle per skill key (`provider:id`).
  const [installPhases, setInstallPhases] = useState<Record<string, InstallPhase>>({})
  // Locally-installed override so rows flip to Installed without a refetch.
  const [installedOverride, setInstalledOverride] = useState<Set<string>>(new Set())
  const [selectedKey, setSelectedKey] = useState<string | null>(null)
  // Narrow-viewport mode: the detail pane replaces the list (single-pane).
  // Only set by explicit row clicks so keyboard arrow-selection doesn't
  // yank the list away on small screens.
  const [mobileDetail, setMobileDetail] = useState(false)
  const narrow = useIsMobile()
  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement | null>(null)
  // The results column is capped by the modal, and with the scrollbar hidden
  // until scroll a mouse user saw a list that just ended. The bottom fade says
  // more skills sit below (see MORE_BELOW_MASK).
  const [attachList, listEdges, remeasureList] = useScrollEdgesY<HTMLDivElement>()
  const setListNode = useCallback((node: HTMLDivElement | null) => {
    listRef.current = node
    attachList(node)
  }, [attachList])

  const handleQueryChange = useCallback((value: string) => {
    setQuery(value)
    if (debounceRef.current) clearTimeout(debounceRef.current)
    debounceRef.current = setTimeout(() => setDebouncedQuery(value), 300)
  }, [])

  // Clear any pending debounce timer on unmount.
  useEffect(() => () => {
    if (debounceRef.current) clearTimeout(debounceRef.current)
  }, [])

  // Installed state has no store of its own -- the backend derives it from
  // the skills directory on every search. Reset the session-local optimistic
  // state and refetch on each open so deletions made while the modal was
  // closed are reflected.
  useEffect(() => {
    if (open) {
      setInstalledOverride(new Set())
      setInstallPhases({})
      queryClient.invalidateQueries({ queryKey: ['discover-skills'] })
    }
  }, [open, queryClient])

  const clearQuery = useCallback(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current)
    setQuery('')
    setDebouncedQuery('')
    setSelectedKey(null)
    setMobileDetail(false)
    inputRef.current?.focus()
  }, [])

  const searching = debouncedQuery.length >= 2
  const { data, isLoading, isFetching, error: discoverError } = useQuery({
    // Below 2 characters the modal shows the bundled featured list instead of
    // an empty "type to search" screen; typing still searches.
    queryKey: ['discover-skills', searching ? debouncedQuery : ''],
    queryFn: () => (searching ? api.discoverSkills(debouncedQuery) : api.discoverSkills('', { featured: true })),
    enabled: open,
    retry: false,
    staleTime: 30_000,
  })

  const results = useMemo(() => data?.results ?? [], [data])
  // New results or an install note change the rows, not the column's own box,
  // so no observer on the column sees it.
  useEffect(() => { remeasureList() }, [results, installPhases, remeasureList])
  const providers = data?.providers ?? []
  const failureLines = providerFailureLines(data?.provider_outcomes ?? [])
  // Every provider failed and nothing came back: "no skills found" would claim we
  // looked, so the reasons replace it.
  const nothingAnswered = results.length === 0 && failureLines.length > 0 &&
    failureLines.length === (data?.provider_outcomes ?? []).length

  const skillKey = (s: DiscoveredSkill) => `${s.provider}:${s.id}`
  const selectedSkill = results.find(s => skillKey(s) === selectedKey) ?? null
  const isInstalled = (s: DiscoveredSkill) => s.installed || installedOverride.has(skillKey(s))

  // Reset selection when the result set changes (new search). `data` is
  // referentially stable between renders (react-query cache), unlike the
  // derived `results` array which would churn this effect every render.
  // mobileDetail needs no reset here: the detail pane only renders when a
  // selected skill actually exists in the current results.
  useEffect(() => {
    const next = data?.results ?? []
    setSelectedKey(prev => (prev && next.some(s => skillKey(s) === prev) ? prev : null))
  }, [data])

  const setPhase = useCallback((key: string, phase: InstallPhase | null) => {
    setInstallPhases(prev => {
      const next = { ...prev }
      if (phase === null) delete next[key]
      else next[key] = phase
      return next
    })
  }, [])

  // The digest of the preview each skill's pane last put on screen. A re-read that
  // lands while the pane is closed or shows another skill never reaches it.
  const shownDigests = useRef(new Map<string, string>())
  const noteShown = useCallback((skill: DiscoveredSkill, digest: string) => {
    shownDigests.current.set(`${skill.provider}:${skill.id}`, digest)
  }, [])

  const installMutation = useMutation({
    mutationFn: ({ skill, overwrite }: { skill: DiscoveredSkill; overwrite?: boolean; reinstall?: boolean }) =>
      // The preview the person saw, so the install writes those files and no others.
      api.installDiscoveredSkill(skill.provider, skill.id, { overwrite, bundleSha256: shownDigests.current.get(skillKey(skill)) }),
    onMutate: ({ skill }) => setPhase(skillKey(skill), { step: 'installing' }),
    onSuccess: (result, { skill, reinstall }) => {
      const key = skillKey(skill)
      setPhase(key, {
        step: 'done',
        fileCount: result.file_count,
        kind: result.kind,
        reinstalled: !!reinstall && result.kind === 'updated',
        earlierKey: result.earlier_key ?? '',
      })
      setInstalledOverride(prev => new Set(prev).add(key))
      queryClient.invalidateQueries({ queryKey: ['skills'] })
      queryClient.invalidateQueries({ queryKey: ['skill-tree'] })
      queryClient.invalidateQueries({ queryKey: ['skill-file'] })
      // An installed skill is a new live skill for the overlap audit.
      queryClient.invalidateQueries({ queryKey: ['skills-audit'] })
    },
    onError: async (err, { skill, overwrite }) => {
      const key = skillKey(skill)
      if (apiErrorCode(err) === 'bundle_changed') {
        // Open the refused skill and read its preview again.
        setSelectedKey(key)
        setMobileDetail(true)
        await queryClient.refetchQueries({ queryKey: ['skill-preview', skill.provider, skill.id] })
        setPhase(key, { step: 'error', message: err instanceof Error ? err.message : String(err) })
      } else if (overwrite && apiErrorCode(err) === 'exists') {
        // The folder is not recorded as this skill, so a second overwrite is refused too:
        // name the folder to move instead of offering Overwrite again.
        setPhase(key, {
          step: 'error',
          message: i18nT('components.skillBrowserModal.overwrite_refused', { key: apiErrorField(err, 'key') }),
        })
      } else if (err instanceof ApiError && err.status === 409) {
        setPhase(key, { step: 'conflict', key })
      } else {
        setPhase(key, { step: 'error', message: err instanceof Error ? err.message : String(err) })
      }
    },
  })

  const handleInstall = useCallback((skill: DiscoveredSkill, overwrite?: boolean, reinstall?: boolean) => {
    installMutation.mutate({ skill, overwrite, reinstall })
  }, [installMutation])

  // Keyboard navigation: ArrowDown/ArrowUp move selection, Enter installs
  // the selected skill. Works from the search input and the list itself.
  const moveSelection = useCallback((delta: number) => {
    if (results.length === 0) return
    const idx = results.findIndex(s => skillKey(s) === selectedKey)
    const next = idx === -1
      ? (delta > 0 ? 0 : results.length - 1)
      : Math.min(Math.max(idx + delta, 0), results.length - 1)
    const key = skillKey(results[next])
    setSelectedKey(key)
    // Keep the active row visible in the scrollable list (guarded: jsdom
    // does not implement scrollIntoView).
    const el = listRef.current?.querySelector(`[data-skill-key="${CSS.escape(key)}"]`)
    el?.scrollIntoView?.({ block: 'nearest' })
  }, [results, selectedKey])

  const handleKeyDown = useCallback((e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); moveSelection(1) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); moveSelection(-1) }
    else if (e.key === 'Enter' && selectedSkill && !(selectedSkill.installed || installedOverride.has(skillKey(selectedSkill)))) {
      // Only the Enter branch is claimed — arrow navigation stays untouched.
      if (!ime.claimEnter(e)) return
      const phase = installPhases[skillKey(selectedSkill)]
      if (!phase || phase.step === 'error') handleInstall(selectedSkill)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `ime` stays out on purpose: useImeGuard hands back a fresh object per render whose claimEnter closes over a ref-held latch, so any copy reads the live composition state when the key fires. Listing it would rebuild the handler (and re-prop both the search bar and every row) every render for no gain.
  }, [moveSelection, selectedSkill, installedOverride, installPhases, handleInstall])

  return (
    <Modal open={open} onClose={onClose} title={i18nT('components.skillBrowserModal.add_skill')} maxWidth={1100} height="85vh"
      headerActions={
        isFetching ? <RefreshCw size={14} className="text-muted animate-spin" /> : undefined
      }
    >
      <div className="flex flex-col h-full min-h-0">
        <DiscoverySearchBar
          ref={inputRef}
          idPrefix="skill"
          subject="skills"
          query={query}
          debouncedQuery={debouncedQuery}
          providers={providers}
          resultCount={results.length}
          isLoading={isLoading}
          hasResults={results.length > 0}
          activeDescendant={selectedKey}
          onQueryChange={handleQueryChange}
          onKeyDown={handleKeyDown}
          onClear={clearQuery}
          inputProps={ime.bindComposition()}
        />

        {!isLoading && searching && failureLines.length > 0 && (
          <div className="mb-3 space-y-2">
            {failureLines.map(line => (
              <ErrorNotice
                key={line}
                variant={nothingAnswered ? 'block' : 'inline'}
                message={line}
                askAgent
                onHandoff={onClose}
                testId="skill-browser-provider-error"
              />
            ))}
          </div>
        )}

        {/* A request that failed is not an empty list: say so instead of
            falling back to the type-to-search hint. */}
        {discoverError ? (
          <div className="py-6 px-4">
            <ErrorNotice
              message={errMessage(discoverError) || i18nT('components.skillBrowserModal.search_failed')}
              askAgent
              onHandoff={onClose}
              testId="skill-browser-search-error"
            />
          </div>
        ) : !nothingAnswered && (
          <DiscoveryStates debouncedQuery={debouncedQuery} isLoading={isLoading} resultCount={results.length} noun="skills" featuredLabel={i18nT('components.skillBrowserModal.popular_skills')} />
        )}

        {/* Two-pane on md+: results list (left) + detail preview (right).
            Single-pane below md: the list fills the modal; clicking a row
            swaps to the detail view with a Back button. */}
        {results.length > 0 && (
          <div className="flex gap-3 flex-1 min-h-0">
            <div
              ref={setListNode}
              id="skill-results-list"
              role="listbox"
              aria-label={i18nT('components.skillBrowserModal.skill_search_results')}
              className={`${selectedSkill && mobileDetail ? 'hidden md:block' : 'block'} w-full md:w-[40%] md:shrink-0 overflow-y-auto space-y-1.5 pr-1 ${listEdges.bottom ? MORE_BELOW_MASK : ''}`}
            >
              {results.map(skill => {
                const key = skillKey(skill)
                const active = key === selectedKey
                const phase = installPhases[key]
                return (
                  <div
                    key={key}
                    id={`skill-opt-${key}`}
                    data-skill-key={key}
                    role="option"
                    aria-selected={active}
                    aria-label={skill.name}
                    tabIndex={active ? 0 : -1}
                    onKeyDown={handleKeyDown}
                    className={`px-3 py-2.5 rounded-lg cursor-pointer transition-colors border ${
                      active
                        ? 'bg-bg-hover border-accent/50'
                        : 'border-transparent hover:bg-bg-hover hover:border-border'
                    }`}
                    onClick={() => { setSelectedKey(key); setMobileDetail(true) }}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="text-sm font-medium text-text-strong truncate">
                            {skill.name}
                          </span>
                          <span className="shrink-0 text-[10px] px-1.5 py-0.5 rounded-full bg-accent/15 text-accent font-medium">
                            {skill.display_provider}
                          </span>
                        </div>
                        <div className="mt-0.5 flex items-center gap-2 text-xs text-muted">
                          {(skill.installs ?? 0) > 0 && (
                            <span className="flex items-center gap-1 shrink-0">
                              <Download size={11} aria-hidden="true" />
                              {formatInstalls(skill.installs!)} {i18nT('components.skillBrowserModal.installs')}
                            </span>
                          )}
                          {skill.description && (
                            <span className="truncate">{skill.description}</span>
                          )}
                        </div>
                        {/* No hand-off here: the row is a listbox option, and a
                            button nested in it is off the list's keyboard path.
                            Selecting the row shows the same failure in the
                            detail pane, where the notice carries the hand-off. */}
                        {phase?.step === 'error' && (
                          <ErrorNotice variant="inline" message={phase.message} className="mt-1" />
                        )}
                        <EarlierCopyNote phase={phase} className="mt-1 text-[12px] text-muted break-words" />
                      </div>
                      <div className="shrink-0 mt-0.5">
                        <InstallStatus
                          skill={skill}
                          installed={isInstalled(skill)}
                          phase={phase}
                          onInstall={handleInstall}
                        />
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>

            <div className={`${selectedSkill && mobileDetail ? 'flex' : 'hidden md:flex'} flex-col flex-1 min-w-0 min-h-0 md:border-l border-border md:pl-3`}>
              {/* A narrow window mounts the pane only while it is open, so no preview is read behind the list. */}
              {selectedSkill && (!narrow || mobileDetail) ? (
                <>
                  {/* Back button stays fixed above the scrollable detail content */}
                  <div className="md:hidden mb-2 shrink-0">
                    <Btn onClick={() => setMobileDetail(false)}>
                      <ArrowLeft size={14} aria-hidden="true" /> {i18nT('components.skillBrowserModal.back_to_results')}
                    </Btn>
                  </div>
                  <div className="flex-1 min-h-0 overflow-y-auto">
                    <SkillDetailPanel
                      skill={selectedSkill}
                      installed={isInstalled(selectedSkill)}
                      phase={installPhases[skillKey(selectedSkill)]}
                      onInstall={handleInstall}
                      onShown={noteShown}
                      onHandoff={onClose}
                    />
                  </div>
                </>
              ) : (
                <div className="flex items-center justify-center h-full text-muted text-sm">
                  {i18nT('components.skillBrowserModal.select_a_skill_to_preview')}
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </Modal>
  )
}

/** Install button / status indicator, shared by list rows and detail pane. */
function InstallStatus({
  skill,
  installed,
  phase,
  onInstall,
  large,
  reinstallHintId,
}: {
  skill: DiscoveredSkill
  installed: boolean
  phase: InstallPhase | undefined
  onInstall: (skill: DiscoveredSkill, overwrite?: boolean, reinstall?: boolean) => void
  large?: boolean
  /** Id of the line saying Reinstall replaces the local copy, read with the button. */
  reinstallHintId?: string
}) {
  const iconSize = large ? 14 : 12

  if (phase?.step === 'installing') {
    return (
      <span className="flex items-center gap-1.5 text-xs text-muted" role="status">
        <Loader2 size={iconSize} className="animate-spin" aria-hidden="true" />
        {i18nT('components.skillBrowserModal.installing')}
      </span>
    )
  }
  if (phase?.step === 'done') {
    return (
      <span className="flex items-center gap-1 text-xs text-ok" role="status">
        <Check size={iconSize} aria-hidden="true" />
        {phase.reinstalled
          ? (phase.fileCount > 1 ? i18nT('components.skillBrowserModal.reinstalled_files', { count: phase.fileCount }) : i18nT('components.skillBrowserModal.reinstalled'))
          : (phase.fileCount > 1 ? i18nT('components.skillBrowserModal.installed_files', { count: phase.fileCount }) : i18nT('components.skillBrowserModal.installed'))}
      </span>
    )
  }
  if (phase?.step === 'conflict') {
    return (
      <span className="flex items-center gap-1.5 text-xs">
        <span className="flex items-center gap-1 text-warn">
          <AlertTriangle size={iconSize} aria-hidden="true" /> {i18nT('components.skillBrowserModal.exists')}
        </span>
        <Btn onClick={(e: React.MouseEvent) => { e.stopPropagation(); onInstall(skill, true) }}>
          {i18nT('components.skillBrowserModal.overwrite')}
        </Btn>
      </span>
    )
  }
  if (installed) {
    const badge = (
      <span className="flex items-center gap-1 text-xs text-ok">
        <Check size={iconSize} aria-hidden="true" /> {i18nT('components.skillBrowserModal.installed')}
      </span>
    )
    // The detail pane is where an installed skill can be fetched again (an
    // upstream change). The list row keeps the bare badge: a button nested in
    // a listbox option is off the list's keyboard path.
    if (!large) return badge
    return (
      <span className="flex items-center gap-1.5">
        {badge}
        <Btn
          aria-describedby={reinstallHintId}
          onClick={(e: React.MouseEvent) => { e.stopPropagation(); onInstall(skill, true, true) }}
        >
          <RefreshCw size={iconSize} aria-hidden="true" />
          {i18nT('components.skillBrowserModal.reinstall')}
        </Btn>
      </span>
    )
  }
  return (
    <Btn
      primary={large}
      onClick={(e: React.MouseEvent) => { e.stopPropagation(); onInstall(skill) }}
    >
      <Download size={iconSize} aria-hidden="true" />
      {large ? i18nT('components.skillBrowserModal.install_skill') : i18nT('components.skillBrowserModal.install')}
    </Btn>
  )
}

/** Names the earlier-key folder an overwrite left in place, once the new copy is installed. */
function EarlierCopyNote({ phase, className }: { phase: InstallPhase | undefined; className: string }) {
  if (phase?.step !== 'done' || !phase.earlierKey) return null
  return (
    <p className={className} role="status">
      {i18nT('components.skillBrowserModal.earlier_copy_kept', { key: phase.earlierKey })}
    </p>
  )
}

/** Detail pane: full SKILL.md preview + bundle manifest, fetched lazily. */
function SkillDetailPanel({
  skill,
  installed,
  phase,
  onInstall,
  onShown,
  onHandoff,
}: {
  skill: DiscoveredSkill
  installed: boolean
  phase: InstallPhase | undefined
  onInstall: (skill: DiscoveredSkill, overwrite?: boolean, reinstall?: boolean) => void
  /** Told the digest of each preview this pane puts on screen: the one Install sends. */
  onShown: (skill: DiscoveredSkill, digest: string) => void
  /** Closes the modal once an agent hand-off proceeds, so the chat it navigates to is visible. */
  onHandoff: () => void
}) {
  const { data: preview, isLoading: previewLoading } = useQuery({
    queryKey: ['skill-preview', skill.provider, skill.id],
    queryFn: () => api.previewDiscoveredSkill(skill.provider, skill.id),
    staleTime: 60_000,
  })
  // A failed read carries no digest, so Install keeps checking the files shown before it.
  const shownDigest = preview?.bundle_sha256
  useEffect(() => { if (shownDigest) onShown(skill, shownDigest) }, [skill, shownDigest, onShown])
  // The bundle file list is capped at max-h-40; the bottom fade says more
  // files sit below. Opening the <details> resizes the list, which the
  // observer sees; a new preview swaps the rows, which it does not.
  const [attachFileList, fileListEdges, remeasureFileList] = useScrollEdgesY<HTMLUListElement>()
  useEffect(() => { remeasureFileList() }, [preview, remeasureFileList])

  // Same presentation as the installed-skill viewer (SkillDirectoryBrowser):
  // frontmatter parsed into the labeled meta strip, body rendered without
  // the YAML block (CommonMark would garble ---key: value--- into a heading).
  const parsed = useMemo(
    () => parseFrontmatter(preview?.content ?? ''),
    [preview?.content],
  )
  const stripDescription = parsed.meta.description || preview?.description || skill.description || ''
  const stripTriggers = parsed.meta.triggers ?? ''
  const stripTags = parsed.meta.tags || (skill.tags && skill.tags.length > 0 ? skill.tags.join(', ') : '')
  // Reinstall overwrites the local copy at once, so the pane says so beside it. A skill
  // installed only under its earlier key is not replaced: Reinstall adds a new copy.
  const reinstallHintId = useId()
  const showsReinstall = installed && !skill.earlier_key && (!phase || phase.step === 'error')

  return (
    <div className="pb-2">
      <div className="flex items-start justify-between gap-2 mb-1">
        <div className="flex items-center gap-2 min-w-0">
          <h3 className="text-base font-semibold text-text-strong truncate">{skill.name}</h3>
          <span className="shrink-0 text-[10px] px-1.5 py-0.5 rounded-full bg-accent/15 text-accent font-medium">
            {skill.display_provider}
          </span>
        </div>
        <div className="shrink-0">
          <InstallStatus
            skill={skill}
            installed={installed}
            phase={phase}
            onInstall={onInstall}
            large
            reinstallHintId={showsReinstall ? reinstallHintId : undefined}
          />
        </div>
      </div>
      {showsReinstall && (
        <p id={reinstallHintId} className="text-xs text-muted mb-1">
          {i18nT('components.skillBrowserModal.reinstall_hint', { provider: skill.display_provider })}
        </p>
      )}
      <EarlierCopyNote phase={phase} className="text-[12px] text-muted mb-1 break-words" />

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted mb-3">
        {(preview?.author || skill.author) && <span>{i18nT('components.skillBrowserModal.by_author', { author: preview?.author || skill.author })}</span>}
        {(skill.installs ?? 0) > 0 && (
          <span className="flex items-center gap-1">
            <Download size={11} aria-hidden="true" /> {formatInstalls(skill.installs!)} {i18nT('components.skillBrowserModal.installs')}
          </span>
        )}
        {preview?.license && <span>{i18nT('components.skillBrowserModal.license')} {preview.license}</span>}
        {(preview?.file_count ?? 0) > 0 && (
          <span className="flex items-center gap-1">
            <FileText size={11} aria-hidden="true" /> {i18nT('components.skillBrowserModal.file', { count: preview!.file_count })}
          </span>
        )}
        {safeHttpUrl(skill.repo_url ?? '') && (
          <a
            href={safeHttpUrl(skill.repo_url ?? '')!}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-accent hover:underline"
          >
            <ExternalLink size={11} aria-hidden="true" /> {i18nT('components.skillBrowserModal.source')}
          </a>
        )}
      </div>

      {/* An install failure loses nothing: the modal holds no draft, so the
          hand-off is on, and the modal closes so the chat is visible. */}
      {phase?.step === 'error' && (
        <ErrorNotice message={phase.message} askAgent onHandoff={onHandoff} className="mb-3" />
      )}

      {previewLoading ? (
        <div className="flex items-center gap-2 text-xs text-muted" role="status">
          <Loader2 size={12} className="animate-spin" aria-hidden="true" /> {i18nT('components.skillBrowserModal.loading_preview')}
        </div>
      ) : preview?.content ? (
        <>
          <SkillMetaStrip
            description={stripDescription}
            triggers={stripTriggers}
            tags={stripTags}
          />
          <div className="text-sm leading-relaxed">
            <MarkdownRenderer content={parsed.body} />
          </div>
        </>
      ) : (
        <>
          {preview?.error && (
            <ErrorNotice variant="inline" message={preview.error} askAgent onHandoff={onHandoff} className="mb-2" testId="skill-preview-error" />
          )}
          <p className="text-sm text-muted">
            {stripDescription || i18nT('components.skillBrowserModal.no_preview_available')}
          </p>
        </>
      )}

      {(preview?.files?.length ?? 0) > 1 && (
        <details className="mt-4">
          <summary className="text-xs text-muted cursor-pointer hover:text-text">
            {i18nT('components.skillBrowserModal.bundle_contents_count', { count: preview!.file_count })}
          </summary>
          <ul ref={attachFileList} data-testid="skill-bundle-file-list" className={`mt-1.5 text-xs text-muted font-mono space-y-0.5 max-h-40 overflow-y-auto ${fileListEdges.bottom ? MORE_BELOW_MASK : ''}`}>
            {preview!.files!.map(f => <li key={f}>{f}</li>)}
          </ul>
        </details>
      )}
    </div>
  )
}
