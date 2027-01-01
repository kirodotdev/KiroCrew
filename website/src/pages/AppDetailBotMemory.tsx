/**
 * The app detail page's Bot memory control, inside the "Bots this app can reach"
 * card: the Bot memory the app's Crew API `bots:chat` grant gets, `read` (the
 * default) or `read_write`, the same choice the install approval offers. A change
 * is saved at once (`PUT /api/apps/{name}/bot-memory`) and a grant that is on takes
 * it at once; bot messaging serves the app only at `read_write`.
 *
 * Owner only, like every app setting: the gateway refuses any other caller.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../api/client'
import type { AppBotMemory } from '../api/client/apps'
import BotMemoryChoice from '../components/appstore/BotMemoryChoice'
import ErrorNotice from '../components/ErrorNotice'
import OwnerOnly from '../components/OwnerOnly'
import { i18nT } from '../i18n/t'

/** The Bot memory that holds for *appName* now, read again on mount and on focus: a
 * change made in another tab must not leave this one showing the old grant. */
export function useAppBotMemory(appName: string, enabled = true) {
  return useQuery<{ memory: AppBotMemory }>({
    queryKey: ['apps', appName, 'bot-memory'],
    queryFn: () => api.getAppBotMemory(appName),
    enabled: enabled && !!appName,
    staleTime: 0,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
  })
}

export default function AppDetailBotMemory({ appName, askAgent = true }: {
  appName: string
  /** The error notice may hand off to an agent: nothing unsaved beside it would be lost. */
  askAgent?: boolean
}) {
  const qc = useQueryClient()
  const key = ['apps', appName, 'bot-memory']
  const memory = useAppBotMemory(appName)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')
  const change = async (next: AppBotMemory) => {
    setSaving(true)
    setSaved(false)
    setError('')
    try {
      const result = await api.setAppBotMemory(appName, next)
      qc.setQueryData(key, result)
      // Every reader of it (the staged approval lines too) reads the new grant.
      void qc.invalidateQueries({ queryKey: key })
      setSaved(true)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }
  const failed = error || (memory.error instanceof Error ? memory.error.message : '')
  return (
    <OwnerOnly action="app_bot_memory.write">
      <section className="mt-4 border-t border-border pt-3" data-testid="app-bot-memory">
        <BotMemoryChoice
          name={`bot-memory-${appName}`}
          value={memory.data?.memory ?? null}
          onChange={next => { void change(next) }}
          disabled={!memory.data || saving}
          testId="app-bot-memory-choice"
        />
        {saved && <div className="mt-1 text-[12px] text-ok-text" role="status">{i18nT('components.appstore.botMemoryChoice.saved')}</div>}
        {failed && <ErrorNotice message={failed} variant="inline" askAgent={askAgent} />}
      </section>
    </OwnerOnly>
  )
}
