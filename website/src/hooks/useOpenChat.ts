import { useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import { useGuardedLeave } from '../components/NavigationLeaveGuard'
import { useAppDispatch } from '../store'
import { switchSlot } from '../store/chatSlice'

/** Open a dashboard chat by key, the way every other "Go to chat" does. The page
 *  on screen is asked first, since a launch form on it may hold typed inputs;
 *  `before` runs only once it agrees. */
export function useOpenChat(): (slotKey: string, before?: () => void) => void {
  const dispatch = useAppDispatch()
  const navigate = useNavigate()
  const leave = useGuardedLeave()
  return useCallback(
    (slotKey: string, before?: () => void) =>
      leave(() => {
        before?.()
        // A person's click on "Open chat", like every other run card's link.
        dispatch(switchSlot({ key: slotKey, announceOnMissing: true, gesture: true }))
        navigate('/chat')
      }, '/chat'),
    [dispatch, navigate, leave],
  )
}
