import { useState } from 'react'
import { useNavigate } from 'react-router-dom'

import { api } from '../api/client'
import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { i18nT } from '../i18n/t'
import { useAppDispatch, useAppSelector } from '../store'
import { sseStatus } from '../store/dashboardSlice'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { Btn } from './ui'
import { settingsPath } from './settingsPath'
import { APP_NOTICE_CLASS } from './appNoticeLayout'

/**
 * The one-time notice for an owner who had the old YOLO on: it is now Trust on
 * all chats (or Normal, where the policy denies Trust), and the new YOLO is off in
 * Settings > Security. Shown while the
 * gateway's `status.yolo_migration_notice` is true, to the machine owner only
 * (the dismiss route is the owner's). Dismiss records it on the gateway, so no
 * other browser shows it again.
 */
export default function YoloMigrationNotice() {
  const dispatch = useAppDispatch()
  const navigate = useNavigate()
  const pending = useAppSelector(s => s.dashboard.status?.yolo_migration_notice === true)
  // The policy denies Trust: the chats stayed on Normal, and the notice says that instead.
  const keptNormal = useAppSelector(s => s.dashboard.status?.yolo_migration_kept_normal === true)
  const { owner } = useViewerIsNotOwner(dashboardQueryClient)
  const [hidden, setHidden] = useState(false)
  const [failed, setFailed] = useState(false)
  if (failed) {
    return (
      <ErrorNotice
        className={APP_NOTICE_CLASS}
        message={i18nT('components.yoloMigrationNotice.dismiss_failed')}
        askAgent
        onDismiss={() => setFailed(false)}
      />
    )
  }
  if (!pending || !owner || hidden) return null
  const dismiss = () => {
    setHidden(true)
    api.dismissYoloMigrationNotice()
      .then(() => api.status().then(s => { dispatch(sseStatus(s)) }).catch(() => {}))
      // Not saved: the banner is still owed, so closing the error brings it back.
      .catch(() => { setHidden(false); setFailed(true) })
  }
  return (
    <StatusNotice
      className={APP_NOTICE_CLASS}
      tone="warn"
      testId="yolo-migration-notice"
      message={keptNormal ? i18nT('components.yoloMigrationNotice.message_normal') : i18nT('components.yoloMigrationNotice.message')}
      onDismiss={dismiss}
      footer={(
        <div className="mt-1.5">
          <Btn
            type="button"
            className="text-[12px]"
            onClick={() => navigate(settingsPath({ tab: 'security', sub: 'approval' }))}
          >
            {i18nT('components.approvalModePicker.open_settings')}
          </Btn>
        </div>
      )}
    />
  )
}
