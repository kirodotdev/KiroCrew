import { fireEvent, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { server } from '../../integration/mocks/server'
import { renderWithProviders } from '../test/helpers'
import ConnectedServerDesktopRunner from './ConnectedServerDesktopRunner'
import type { ConnectedServerDesktopRunner as DesktopRunner } from '../api/client'

const SID = 'ps-aaaaaaaaaaaa'
const URL_ = `*/api/connected-servers/${SID}/desktop-runner`

const runner = (over: Partial<DesktopRunner> = {}): DesktopRunner => ({
  on: true, state: 'ready', detail: '', name: 'ada-pc', ...over,
})

describe('ConnectedServerDesktopRunner', () => {
  it('is on with the name the server knows, and turns off inline', async () => {
    const bodies: unknown[] = []
    server.use(
      http.get(URL_, () => HttpResponse.json(runner())),
      http.put(URL_, async ({ request }) => {
        bodies.push(await request.json())
        return HttpResponse.json(runner({ on: false, state: 'off' }))
      }),
    )
    renderWithProviders(<ConnectedServerDesktopRunner serverId={SID} />)
    const toggle = await screen.findByRole('switch')
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
    expect(screen.getByTestId('connected-server-desktop-runner')).toHaveTextContent('ada-pc')
    fireEvent.click(toggle)
    await waitFor(() => expect(bodies).toEqual([{ on: false }]))
    await waitFor(() => expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'false'))
    expect(screen.getByTestId('connected-server-desktop-runner')).not.toHaveTextContent('ada-pc')
  })

  it('says what to turn on when Session Environments is off', async () => {
    server.use(http.get(URL_, () => HttpResponse.json(runner({ state: 'feature_off' }))))
    renderWithProviders(<ConnectedServerDesktopRunner serverId={SID} />)
    expect(await screen.findByText(/Feature Previews/)).toBeInTheDocument()
  })
})
