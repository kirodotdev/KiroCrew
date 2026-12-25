/**
 * Settings ▸ Chat ▸ Side Panel ▸ File Preview Size (`dashboard.file_preview_max_kb`).
 *
 * How much of a file the side panel opens whole, in KB of 1,024 characters. The
 * gateway enforces it: `/api/file-read` cuts a longer file and `/api/file-write`
 * refuses a longer save, so this row only picks the figure. Both routes read it
 * on every request, so a save applies to the next open with no restart.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { saveFailureText } from '../../api/apiError'
import { SettingsSelect } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { fileReadQueryKey } from '../../utils/fileReadQuery'
import {
  FILE_PREVIEW_MAX_KB_CHOICES, FILE_PREVIEW_MAX_KB_DEFAULT, FILE_PREVIEW_MAX_KB_PATH,
  type KirocrewConfigShape,
} from './chatPanelOptions'

/** A choice as the row shows it: a preset in MB (500 → 0.5, 1024 → 1), and a
 *  hand-edited value in exact KB, so it never reads the same as a preset. */
function sizeLabel(kb: number): string {
  if (!FILE_PREVIEW_MAX_KB_CHOICES.includes(kb)) {
    return i18nT('pages.settings.chatPanel.file_preview_limit_kb', { size: fmtNumber(kb) })
  }
  const size = fmtNumber(Math.round((kb / 1024) * 10) / 10)
  return kb === FILE_PREVIEW_MAX_KB_DEFAULT
    ? i18nT('pages.settings.chatPanel.file_preview_limit_default', { size })
    : i18nT('pages.settings.chatPanel.file_preview_limit_mb', { size })
}

export function FilePreviewLimitSetting() {
  const qc = useQueryClient()
  const config = useQuery<KirocrewConfigShape>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  // The GET serializes the LOADED config, so a hand-edited value shows as the
  // clamped figure in force; one that is not a listed choice is listed too.
  const saved = config.data?.dashboard?.file_preview_max_kb ?? FILE_PREVIEW_MAX_KB_DEFAULT
  const choices = FILE_PREVIEW_MAX_KB_CHOICES.includes(saved)
    ? [...FILE_PREVIEW_MAX_KB_CHOICES]
    : [...FILE_PREVIEW_MAX_KB_CHOICES, saved].sort((a, b) => a - b)
  const save = useMutation({
    mutationFn: (kb: number) => api.patchConfig(FILE_PREVIEW_MAX_KB_PATH, kb),
    // A cached read was cut at the old limit, so every one is re-read on its
    // next use under the new one.
    onSuccess: () => Promise.all([
      qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }),
      qc.invalidateQueries({ queryKey: [fileReadQueryKey('')[0]] }),
    ]),
  })
  return (
    <>
      <SettingsSelect
        label={i18nT('pages.settings.chatPanel.file_preview_limit')}
        hint={i18nT('pages.settings.chatPanel.file_preview_limit_hint')}
        value={String(saved)}
        options={choices.map(String)}
        optionLabels={choices.map(sizeLabel)}
        onChange={v => {
          const kb = Number(v)
          if (kb !== saved) save.mutate(kb)
        }}
        disabled={!config.isSuccess}
        busy={save.isPending}
        configKey="dashboard.file_preview_max_kb"
      />
      {/* No hand-off: ChatPanel holds unsaved drafts around this row (`localRoleOther`,
          `localBudget`, `localKeepChars`), and leaving the page to ask the agent would
          discard them. The row shows the saved value, so picking again is the retry. */}
      <ErrorNotice
        variant="inline"
        message={save.isError ? saveFailureText(save.error, i18nT('pages.settings.chatPanel.file_preview_limit_save_failed')) : null}
      />
    </>
  )
}
