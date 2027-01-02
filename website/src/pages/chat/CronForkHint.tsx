import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react'
import { GitFork } from 'lucide-react'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'

type CronFork = () => Promise<boolean>

interface CronForkContextValue {
  fork: CronFork
  forking: boolean
}

/** Forks the active chat from its first message and opens the child (the chat
 *  page's `useForkSession` flow). Null where the page cannot fork, so the hint
 *  is not drawn. */
export const CronForkContext = createContext<CronForkContextValue | null>(null)

export function CronForkProvider({ fork, children }: { fork: CronFork | null; children: ReactNode }) {
  const [forking, setForking] = useState(false)
  const inFlight = useRef<Promise<boolean> | null>(null)
  const guardedFork = useCallback(() => {
    if (!fork) return Promise.resolve(false)
    if (inFlight.current) return inFlight.current
    setForking(true)
    let forkRequest: Promise<boolean>
    try {
      forkRequest = fork()
    } catch (error) {
      setForking(false)
      return Promise.reject(error)
    }
    const request = forkRequest.finally(() => {
      if (inFlight.current === request) {
        inFlight.current = null
        setForking(false)
      }
    })
    inFlight.current = request
    return request
  }, [fork])
  const value = useMemo(
    () => fork ? { fork: guardedFork, forking } : null,
    [fork, forking, guardedFork],
  )
  return <CronForkContext.Provider value={value}>{children}</CronForkContext.Provider>
}

/** True inside a turn's step fold: the fold dims its rows, so its toggle draws
 *  the hint at full contrast and a refused pill inside it draws none. */
export const CronForkHintInFoldContext = createContext(false)

/** The hint under a cron tab's call that the cron job's profile refused, with
 *  the button that forks the tab (the gateway's `fork_offer` on the refused row). */
export function CronForkHint({ fromFoldToggle = false }: { fromFoldToggle?: boolean } = {}) {
  const context = useContext(CronForkContext)
  const inFold = useContext(CronForkHintInFoldContext)
  if (!context || (inFold && !fromFoldToggle)) return null
  return (
    <div data-testid="cron-fork-hint" className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] leading-5 text-muted">
      <span>{i18nT('pages.chat.cronForkHint.hint')}</span>
      <Btn onClick={() => { void context.fork() }} busy={context.forking} className="px-1.5 py-0.5 text-[12px]">
        <GitFork size={13} aria-hidden />
        {i18nT('pages.chat.cronForkHint.fork')}
      </Btn>
    </div>
  )
}
