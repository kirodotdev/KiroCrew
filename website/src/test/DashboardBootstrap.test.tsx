import type { ReactNode } from 'react'
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import DashboardBootstrap from '../components/DashboardBootstrap'
import { useInAppLinks } from '../components/InAppLinks'

const { refreshScheduler, gateAdmits } = vi.hoisted(() => ({
  refreshScheduler: vi.fn(),
  gateAdmits: { value: false },
}))

vi.mock('../hooks/useRefreshScheduler', () => ({
  useRefreshScheduler: () => refreshScheduler(),
}))

function LinksProbe({ who }: { who: string }) {
  return <div>{`${who} links: ${useInAppLinks() ? 'on' : 'off'}`}</div>
}

// The gate draws its own screens (the prerequisite gate, Harness setup) next to
// the app it admits, the way the real gate does: its screen is not a child.
vi.mock('../components/KiroPrerequisiteGate', () => ({
  default: ({ children }: { children: ReactNode }) => (
    <>
      <LinksProbe who="gate" />
      {gateAdmits.value ? children : null}
    </>
  ),
}))

describe('DashboardBootstrap', () => {
  it('mounts auth recovery even while the prerequisite gate blocks App', () => {
    gateAdmits.value = false
    render(<DashboardBootstrap><div>App</div></DashboardBootstrap>)

    expect(screen.getByText('gate links: off')).toBeInTheDocument()
    expect(screen.queryByText('App')).not.toBeInTheDocument()
    expect(refreshScheduler).toHaveBeenCalledOnce()
  })

  it('turns in-app recovery links on for the app only, not for the gate screens', () => {
    gateAdmits.value = true
    render(<DashboardBootstrap><LinksProbe who="app" /></DashboardBootstrap>)

    expect(screen.getByText('app links: on')).toBeInTheDocument()
    expect(screen.getByText('gate links: off')).toBeInTheDocument()
  })
})
