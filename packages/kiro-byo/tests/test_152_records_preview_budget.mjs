import test from 'node:test'
import assert from 'node:assert/strict'
import { waitForRecordsPreview } from '../ui/records_sync.mjs'

test('a stalled preview cannot block the authoritative Records request', async t => {
  t.mock.timers.enable({apis: ['setTimeout']})
  let startDashboard = false
  let finishPreview
  const preview = new Promise(resolve => { finishPreview = resolve })
  const firstPaint = waitForRecordsPreview(preview, 120).finally(() => { startDashboard = true })
  t.mock.timers.tick(119)
  await Promise.resolve()
  assert.equal(startDashboard, false)
  t.mock.timers.tick(1)
  await firstPaint
  assert.equal(startDashboard, true)
  finishPreview()
})

test('a fast preview or preview failure lets the authoritative request start immediately', async t => {
  t.mock.timers.enable({apis: ['setTimeout']})
  const snapshot = {partial: true}
  assert.equal(await waitForRecordsPreview(Promise.resolve(snapshot), 120), snapshot)
  await assert.rejects(waitForRecordsPreview(Promise.reject(Error('offline')), 120), /offline/)
})
