/**
 * The portal's "working on it" mark: the onboarding's filled looking ghost,
 * floating gently, with a line under it. The float is a transform, which `AppMotionConfig` drops under reduced
 * motion.
 */
import { motion } from 'framer-motion'
import { LookingGhost } from '../assets/onboarding/LookingGhost'

const FLOAT = { y: [0, -6, 0] }
const FLOAT_TIMING = { duration: 2.6, repeat: Infinity, ease: 'easeInOut' } as const

export function GhostLoader({ label, detail }: { label: string; detail?: string }) {
  return (
    <div role="status" aria-live="polite" className="flex flex-col items-center gap-5 text-center" data-testid="ghost-loader">
      <motion.div aria-hidden="true" animate={FLOAT} transition={FLOAT_TIMING} className="flex items-center justify-center">
        <LookingGhost size={72} />
      </motion.div>
      <div>
        <div className="text-base font-semibold text-text-strong">{label}</div>
        {detail && <div className="mt-1 text-[13px] text-muted">{detail}</div>}
      </div>
      <div aria-hidden="true" className="h-1 w-40 overflow-hidden rounded-full bg-bg-hover">
        <motion.div
          className="h-full w-1/3 rounded-full bg-accent"
          animate={{ x: ['-100%', '300%'] }}
          transition={{ duration: 1.4, repeat: Infinity, ease: 'easeInOut' }}
        />
      </div>
    </div>
  )
}

/** The whole page while the portal learns who is here. */
export function BootScreen({ label }: { label: string }) {
  return (
    <div className="flex h-dvh items-center justify-center bg-bg p-safe" data-testid="portal-boot">
      <GhostLoader label={label} />
    </div>
  )
}
