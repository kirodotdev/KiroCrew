import ErrorBoundary from '../../components/ErrorBoundary'
import { TailnetMobileCard } from '../../components/TailnetMobileCard'
import { isOverviewBuiltinSuppressed } from '../overviewBuiltins'

/**
 * Phone access, under Settings > Remote Crew: a guided sequence, not a metric,
 * so it is full width. Its own module so the UI index places the card on that
 * one tab.
 *
 * A distribution that disables tailnet removes it with
 * `suppressOverviewBuiltin('tailnet-mobile')`. The gate sits OUTSIDE the
 * ErrorBoundary and the spacing wrapper so a suppressed build renders no element
 * at all; the core suppresses nothing.
 */
export function PhoneAccessSection() {
  if (isOverviewBuiltinSuppressed('tailnet-mobile')) return null
  return (
    <ErrorBoundary scope="overview-tailnet-mobile" fallback={null}>
      <div className="mt-6">
        <TailnetMobileCard />
      </div>
    </ErrorBoundary>
  )
}
