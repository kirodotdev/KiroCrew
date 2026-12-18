import { useState, useEffect } from 'react'
import { Brain, X, Loader2, Type, Network } from 'lucide-react'
import ErrorNotice, { HiddenWhileWaiting } from '../../components/ErrorNotice'
import type { KnowledgeResult } from './useKnowledgeFetch'

import { i18nT } from '../../i18n/t'
interface Props {
  results: KnowledgeResult[]
  query: string
  loading: boolean
  /** The search request's failure, when it failed (the backend's message). */
  error?: string | null
  /** Re-runs the failed search for the same query. */
  onRetry?: () => void
  onInject: (selected: KnowledgeResult[]) => void
  onSkip: () => void
}

function MatchIcon({ type }: { type: string }) {
  if (type.includes('vector')) return <Brain size={12} className="text-accent" />
  if (type.includes('graph')) return <Network size={12} className="text-accent" />
  return <Type size={12} className="text-muted" />
}

export function KnowledgePicker({ results, query, loading, error, onRetry, onInject, onSkip }: Props) {
  const [selected, setSelected] = useState<Set<string>>(new Set())

  // Update pre-selection when results change (fixes useState initializer bug)
  useEffect(() => {
    setSelected(new Set(results.slice(0, 1).map(r => r.id)))
  }, [results])

  const toggle = (id: string) => {
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id); else next.add(id)
      return next
    })
  }

  if (loading) {
    return (
      <div className="border border-border rounded-lg p-4 mb-3 animate-pulse">
        <div className="flex items-center gap-2 text-muted text-sm">
          <Loader2 size={14} className="animate-spin" /> {i18nT('pages.chat.knowledgePicker.searching_knowledge_for_query', { query })}
        </div>
      </div>
    )
  }

  // Failure before empty: a refused search is not "no knowledge found". The
  // picker sits above the composer, but the composer draft is persisted per
  // slot and an in-chat hand-off opens a fresh slot, so nothing is at risk →
  // hand-off on. The send path cleared the composer before searching, so the
  // title names the query and Retry re-runs it — otherwise the user retypes
  // `@kb …` from memory. Dismiss doubles as the picker's skip. Retry sits on
  // its own row under the notice: the notice already carries two actions
  // (Ask Agent, Dismiss), and a third in the same row is over the
  // `max-two-buttons-per-row` cap.
  if (error) {
    return (
      <div className="mb-3 flex flex-col items-start gap-2">
        <ErrorNotice
          className="w-full"
          title={i18nT('pages.chat.knowledgePicker.search_failed_for_query', { query })}
          message={error}
          askAgent
          onDismiss={onSkip}
        />
        {onRetry && (
          <HiddenWhileWaiting message={error}>
            <button
              type="button"
              onClick={onRetry}
              className="px-3 py-1.5 text-[13px] border border-border rounded bg-transparent text-text hover:bg-bg-hover cursor-pointer"
            >
              {i18nT('pages.chat.knowledgePicker.retry')}
            </button>
          </HiddenWhileWaiting>
        )}
      </div>
    )
  }

  if (!results.length) {
    return (
      <div className="border border-border rounded-lg p-4 mb-3">
        <div className="flex items-center justify-between">
          <span className="text-sm text-muted">{i18nT('pages.chat.knowledgePicker.no_knowledge_found_for_query', { query })}</span>
          <button onClick={onSkip} className="text-[13px] text-accent bg-transparent border-none cursor-pointer">{i18nT('pages.chat.knowledgePicker.dismiss')}</button>
        </div>
      </div>
    )
  }

  const totalTokens = results.filter(r => selected.has(r.id)).reduce((sum, r) => sum + r.tokens, 0)

  return (
    <div className="border border-border rounded-lg p-4 mb-3 bg-card">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2 text-sm font-medium text-text">
          <Brain size={14} className="text-accent" />
          {i18nT('pages.chat.knowledgePicker.knowledge_results_for_query', { query })}
        </div>
        <button onClick={onSkip} className="text-muted hover:text-text bg-transparent border-none cursor-pointer" aria-label={i18nT('pages.chat.knowledgePicker.dismiss_knowledge_results')}>
          <X size={14} />
        </button>
      </div>

      <div className="space-y-2 mb-3">
        {results.map(r => (
          <label key={r.id} htmlFor={`knowledge-${r.id}`} className="flex items-start gap-2 p-2 rounded border border-border hover:border-accent/50 cursor-pointer transition-colors">
            <input
              id={`knowledge-${r.id}`}
              aria-label={r.title}
              type="checkbox"
              checked={selected.has(r.id)}
              onChange={() => toggle(r.id)}
              className="mt-1 accent-accent shrink-0"
            />
            <div className="flex-1 min-w-0">
              <div className="text-[13px] font-medium text-text truncate">{r.title}</div>
              <div className="text-[11px] text-muted mt-0.5 line-clamp-2">{r.summary}</div>
              <div className="flex items-center gap-2 mt-1 text-[10px] text-muted">
                <span className="flex items-center gap-0.5"><MatchIcon type={r.match_type} /> {r.match_type}</span>
                <span>{i18nT('pages.chat.knowledgePicker.tokens_count', { count: r.tokens })}</span>
                {r.source && <span className="truncate max-w-[150px]">{r.source}</span>}
              </div>
            </div>
          </label>
        ))}
      </div>

      <div className="flex items-center justify-between">
        <span className="text-[11px] text-muted">{i18nT('pages.chat.knowledgePicker.selected_count', { count: selected.size })} · {i18nT('pages.chat.knowledgePicker.tokens_count', { count: totalTokens })}</span>
        <div className="flex gap-2">
          <button
            onClick={onSkip}
            className="px-3 py-1.5 text-[13px] border border-border rounded bg-transparent text-text hover:bg-bg-hover cursor-pointer"
          >
            {i18nT('pages.chat.knowledgePicker.cancel')}
          </button>
          <button
            onClick={() => onInject(results.filter(r => selected.has(r.id)))}
            className="px-3 py-1.5 text-[13px] bg-accent text-accent-fg rounded hover:bg-accent/80 cursor-pointer border-none"
          >
            {i18nT('pages.chat.knowledgePicker.inject_context')}
          </button>
        </div>
      </div>
    </div>
  )
}
