/**
 * One row of Settings → Display → Theme → "Custom & Installed Themes": the
 * theme's name and its actions. An editor-created theme offers Edit; an
 * installed pack whose install recorded a GitHub repo or folder offers Refresh,
 * which re-installs it from that recorded source. Both offer Delete.
 */
import { useMutation } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import type { ThemeEntry } from '../../hooks/useTheme'

/** The short commit shown after a refresh, as `git log --oneline` prints it. */
const SHORT_SHA = 7

export function CustomThemeRow({
  theme,
  onEdit,
  onDelete,
  onRefreshed,
}: {
  theme: ThemeEntry
  onEdit: (slug: string) => void
  onDelete: (slug: string) => void
  /** Refetch the theme catalog after a refresh replaced the pack on disk. */
  onRefreshed: () => Promise<unknown>
}) {
  const { t } = useTranslation()
  const slug = theme.value.replace('custom-', '')
  // The selection is left alone: a refreshed pack keeps its slug, so the
  // refetched catalog re-applies it if it is the one in use.
  const refresh = useMutation({
    mutationFn: () => api.refreshTheme(slug),
    onSuccess: async () => {
      await onRefreshed()
    },
  })
  const busy = refresh.isPending
  const canRefresh = theme.installed === true && theme.refreshable === true

  const result = refresh.isSuccess ? refresh.data?.refresh : undefined
  let status: string | null = null
  if (result && !result.changed) status = t('pages.settings.displayPanel.refresh_theme_up_to_date')
  else if (result?.commit) status = t('pages.settings.displayPanel.refresh_theme_updated_to', { commit: result.commit.slice(0, SHORT_SHA) })
  else if (result) status = t('pages.settings.displayPanel.refresh_theme_updated')
  return (
    <div className="flex flex-col gap-1 px-3 py-2 rounded-md bg-bg-elevated border border-border">
      <div className="flex items-center justify-between">
        <span className="text-[13px] text-text font-medium">{theme.label}</span>
        <div className="flex items-center gap-2">
          {!theme.installed && (
            <button className="text-[13px] text-muted hover:text-text cursor-pointer bg-transparent border-none transition-colors" onClick={() => onEdit(slug)}>{t('pages.settings.displayPanel.edit')}</button>
          )}
          {canRefresh && (
            <Btn
              busy={busy}
              onClick={() => refresh.mutate()}
              title={theme.sourceLabel ? t('pages.settings.displayPanel.refresh_theme_source', { source: theme.sourceLabel }) : undefined}
              className="px-0 py-0 border-none text-muted hover:text-text hover:bg-transparent"
            >
              {busy && <Loader2 className="lucide-inline animate-spin" size={13} aria-hidden="true" />}
              {busy ? t('pages.settings.displayPanel.refreshing_theme') : t('pages.settings.displayPanel.refresh_theme')}
            </Btn>
          )}
          <button
            className="text-[13px] text-muted hover:text-danger cursor-pointer bg-transparent border-none transition-colors disabled:cursor-not-allowed disabled:opacity-50"
            disabled={busy}
            onClick={() => onDelete(slug)}
          >
            {t('pages.settings.displayPanel.delete')}
          </button>
        </div>
      </div>
      {status && (
        <span className="text-[12px] text-muted" role="status" aria-live="polite">{status}</span>
      )}
      {/* No hand-off: the install form below may hold a typed URL or path, and
          opening the chat would discard it. Pressing Refresh again is the retry. */}
      {refresh.isError && (
        <ErrorNotice
          variant="inline"
          message={refresh.error instanceof Error && refresh.error.message ? refresh.error.message : t('pages.settings.displayPanel.refresh_theme_failed')}
        />
      )}
      {theme.installed && theme.sourceRecorded === false && (
        <span className="text-[12px] text-muted">{t('pages.settings.displayPanel.refresh_theme_needs_reinstall')}</span>
      )}
    </div>
  )
}
