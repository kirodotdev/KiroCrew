import { describe, expect, it } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import '../api/client'
import type { Card, CardPlanStep } from '../api/cards'
import { fillBody, fillPath, runCardPlan } from './runPlan'

const goalStep: CardPlanStep = {
  method: 'PUT',
  path: '/api/members/{{step0.member_id}}/goals/long-term',
  body: { member: '{{step0.name}}', long_term: 'watch PRs', expected: '' },
  fill: [
    { field: 'slug', source: 'step', step: 0, key: 'member_id', in: 'path' },
    { field: 'member', source: 'step', step: 0, key: 'name' },
  ],
}

describe('runPlan fills', () => {
  it('puts an earlier response into the path, encoded as one segment', () => {
    expect(fillPath(goalStep, [{ member_id: 'm-1a2b', name: 'scout' }])).toBe(
      '/api/members/m-1a2b/goals/long-term',
    )
    expect(fillPath(goalStep, [{ member_id: 'a/b', name: 'scout' }])).toBe(
      '/api/members/a%2Fb/goals/long-term',
    )
  })

  it('leaves the body alone for a path fill and fills its body fields', () => {
    expect(fillBody(goalStep, {}, [{ member_id: 'm-1a2b', name: 'scout' }])).toEqual({
      member: 'scout',
      long_term: 'watch PRs',
      expected: '',
    })
  })

  it('keeps a step without path fills on its planned path', () => {
    const plain: CardPlanStep = { method: 'POST', path: '/api/agents', body: { name: 'scout' } }
    expect(fillPath(plain, [])).toBe('/api/agents')
  })
})

describe('runCardPlan polls', () => {
  const waiting = {
    id: 'c1',
    revision: 1,
    status: 'applying',
    plan: {
      apply: [
        { method: 'POST', path: '/api/connections/mint', body: { slug: 'github' } },
        { method: 'GET', path: '/api/connections/mint?slug=github', repeat: true },
      ],
      undo: null,
    },
  } as unknown as Card
  const busy = () => HttpResponse.json({ error: 'another step of this card is running', code: 'card_busy' }, { status: 409 })

  it("waits its turn when another view's poll of the same step is in flight", async () => {
    const answers = [busy(), HttpResponse.json({ slug: 'github', state: 'granted' })]
    const polled: string[] = []
    server.use(http.get('/api/connections/mint', ({ request }) => {
      polled.push(request.headers.get('x-card-step') ?? '')
      return answers.shift() ?? HttpResponse.json({ slug: 'github', state: 'granted' })
    }))
    const applied = { ...waiting, status: 'applied' } as Card
    // Still waiting after the wait; applied once this view's own poll is granted.
    const records = [waiting, applied]
    let waits = 0
    const outcome = await runCardPlan(waiting, 'apply', {
      resume: { step: 1, responses: [{}] },
      reload: async () => records.shift() ?? applied,
      sleep: async () => { waits += 1 },
    })
    expect(outcome).toEqual({ ok: true, card: applied, response: { slug: 'github', state: 'granted' } })
    expect(polled).toEqual(['1', '1'])
    expect(waits).toBe(1)
  })

  it('stops when the poll it waited behind ended the wait', async () => {
    let polls = 0
    server.use(http.get('/api/connections/mint', () => {
      polls += 1
      return busy()
    }))
    const failed = { ...waiting, status: 'failed' } as Card
    const outcome = await runCardPlan(waiting, 'apply', {
      resume: { step: 1, responses: [{}] },
      reload: async () => failed,
      sleep: async () => {},
      // Bounds the run if the press kept polling: it then fails here, not hangs.
      deadlineMs: 1_000,
    })
    expect(outcome).toEqual({ ok: true, card: failed })
    expect(polls).toBe(1)
  })
})
