import { BellOff } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Btn } from '../ui'

/** The disclosure over the notes Do Not Disturb or a mute silenced, drawn only when
 *  there are some. Its label names the ACTION the press performs, not the state the
 *  rows are in: "Muted (3)" left it ambiguous whether pressing reveals muted rows or
 *  mutes something. The count is in parentheses so neither label needs a plural form. */
export function MutedToggle({ count, shown, onToggle }: { count: number; shown: boolean; onToggle: () => void }) {
  const { t } = useTranslation()
  return (
    <Btn
      type="button"
      aria-pressed={shown}
      className={`px-2 text-[12px] font-medium border-dashed ${shown ? 'bg-bg-hover text-text border-border-strong' : 'text-muted hover:text-text'}`}
      onClick={onToggle}
    >
      <BellOff className="lucide-inline" /> {shown
        ? t('components.notifications.notificationFeed.hide_muted_count', { count })
        : t('components.notifications.notificationFeed.show_muted_count', { count })}
    </Btn>
  )
}
