/**
 * "Share…" in a folder's or a chat's menu (right-click and ⋯ alike): opens the
 * one Share dialog (`ShareDialog`). Drawn only where sharing can work, a server
 * signed in here with runner pools on, so a computer with no server shows no
 * dead entry. A thing already shared says so: "Shared…".
 */
import { Share2 } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { openShareDialog, useSharing, type ShareTarget } from './ShareDialog'

import type { ErrorNoticeMenuItemComponent } from './ErrorNotice'

export default function ShareMenuItem({ Item, target, testId }: { Item: ErrorNoticeMenuItemComponent; target: ShareTarget; testId: string }) {
  const { t } = useTranslation()
  const sharing = useSharing()
  if (!sharing.available) return null
  const shared = (target.kind === 'folder' ? sharing.folders : sharing.sessions).has(target.id)
  return (
    <Item onSelect={() => openShareDialog(target)}>
      <span className="contents" data-testid={testId}>
        <Share2 size={13} /> {shared ? t('components.share.menu_shared') : t('components.share.menu')}
      </span>
    </Item>
  )
}
