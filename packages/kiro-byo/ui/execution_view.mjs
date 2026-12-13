// Mirror the Records API's presentation groups when expanding a broad trace query.
function groupIdentity(row) {
  if (row.run_id) return ['run', row.run_id]
  if (row.turn_id) return ['turn', row.turn_id]
  if (row.session_id) return ['session', row.session_id]
  return ['event', row.event || 'unknown']
}

export function groupTrace(rows, group) {
  return rows.filter(row => {
    const [type, id] = groupIdentity(row)
    return type === group.group_type && String(id).slice(0, type === 'event' ? 128 : 160) === group.group_id
  })
}

const terminalEvents = {
  'turn.failed': 'error',
  'turn.cancelled': 'cancelled',
  'turn.interrupted': 'interrupted',
}
const outcomes = new Set(['success', 'completed', 'error', 'failed', 'cancelled', 'interrupted'])

export function traceOutcome(rows) {
  for (let i = rows.length - 1; i >= 0; i--) {
    const {event, data} = rows[i]
    if (event === 'turn.completed' && outcomes.has(data?.outcome)) return data.outcome
    if (Object.hasOwn(terminalEvents, event)) return terminalEvents[event]
  }
  return ''
}

function stageKind(event) {
  if (event === 'turn.completed' || Object.hasOwn(terminalEvents, event)) return 'result'
  if (/^(?:provider\.retry|run\.recovery\.|execution\.guard\.)/.test(event)) return 'recovery'
  if (/^(?:context\.crew_(?:received|delivery)|context\.budget\.applied|context\.compaction\.committed)$/.test(event)) return 'context'
  if (/^(?:model\.route\.|model\.background_(?:type|auto)\.routed$|selection\.)/.test(event)) return 'routing'
  if (event.startsWith('provider.round.')) return 'model'
  if (/^tool\.(?:call\.completed|dispatch\.blocked|search\.completed)$/.test(event)) return 'tools'
  if (/^agent\.(?:subagent\.|subagents\.started|plan\.)/.test(event)) return 'agents'
  if (event.startsWith('model.execution.')) return 'review'
  return ''
}

export function stageTrace(rows) {
  const stages = []
  const sorted = [...rows].sort((left, right) => (Number(left.timestamp) || 0) - (Number(right.timestamp) || 0))
  for (const row of sorted) {
    const kind = stageKind(String(row.event || ''))
    if (!kind) continue
    const last = stages.at(-1)
    if (last?.kind === kind) last.events.push(row)
    else stages.push({kind, events: [row]})
  }
  return stages
}
