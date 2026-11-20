/**
 * The conductor's or a thread's conversation, in the canvas page's right column. Mounted only
 * while one is open, so the canvas page needs no router or store until then.
 */

import { useNavigate } from 'react-router-dom'
import { useAppDispatch } from '../../../store'
import { switchSlot } from '../../../store/chatSlice'
import { ArtifactChatPanel } from '../../ArtifactChatPanel'
import { useMayLeaveForNavigation } from '../../NavigationLeaveGuard'

export default function SurfaceChatPanel({ slotKey, title, onClose }: { slotKey: string; title: string; onClose: () => void }) {
  const navigate = useNavigate()
  const dispatch = useAppDispatch()
  const mayLeave = useMayLeaveForNavigation()
  return (
    // Docked in the canvas page's right column, which draws the one left border.
    <div className="flex min-h-0 flex-1 flex-col [&>aside]:rounded-none [&>aside]:border-0" data-testid="canvas-surface-panel">
      <ArtifactChatPanel
        title={title}
        slotKey={slotKey}
        creating={false}
        onOpenFull={() => {
          if (!mayLeave()) return
          dispatch(switchSlot(slotKey))
          navigate('/chat')
        }}
        onClose={onClose}
      />
    </div>
  )
}
