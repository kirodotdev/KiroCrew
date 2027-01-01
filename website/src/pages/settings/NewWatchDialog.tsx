import { useEffect, useId, useRef, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Search } from 'lucide-react'

import { api } from '../../api/client'
import type { WatchesView, WatchSource, WatchSourceField } from '../../api/client/watches'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import SearchableSelect from '../../components/SearchableSelect'
import SegmentedControl from '../../components/SegmentedControl'
import { Btn, Checkbox, Input, Textarea } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { connectionErrorText } from '../webhooks/connectionText'
import { Field, StillNeeded, TargetPicker, useTargetPick } from '../webhooks/TargetPicker'
import { WatchTestOutcome } from './WatchTestOutcome'
import { choiceText, fieldExample, fieldText, intervalText, isRareField, sourceText } from './watchText'

const INTERVALS = [15, 60, 300, 900, 3600, 6 * 3600, 86400]
/** `webhooks.LABEL_MAX_LEN` and `webhook_connections.INSTRUCTION_MAX_LEN`. */
const NAME_MAX = 64
const INSTRUCTION_MAX = 2000
/** The settings written as JSON. */
const JSON_FIELDS = new Set(['arguments', 'match', 'skip'])

/** The service of a server that no ready-made settings fit. */
const CUSTOM = 'custom'

type Params = Record<string, string>

function filled(params: Params): Params {
  return Object.fromEntries(Object.entries(params).filter(([, value]) => value.trim() !== ''))
}

/** One setting of a source: a list where the choices are known, else text. */
function SourceField({ source, field, params, servers, onChange }: {
  source: WatchSource
  field: WatchSourceField
  params: Params
  servers: string[]
  onChange: (value: string) => void
}) {
  const id = useId()
  const label = fieldText(source.kind, field)
  const value = params[field.name] ?? ''
  const server = source.kind === 'mcp_tool' && field.name === 'tool' ? params.server ?? '' : ''
  const tools = useQuery({
    queryKey: ['webhooks', 'watch-tools', server],
    queryFn: () => api.watchTools(server),
    enabled: server !== '',
    retry: false,
  })

  if (field.name === 'events' && field.choices.length > 0) {
    // Nothing stored means everything, so an empty value shows every box checked.
    const on = value ? value.split(',') : field.choices
    return (
      <Field label={label}>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          {field.choices.map(choice => (
            <label key={choice} className="flex items-center gap-2 text-[13px] text-text">
              <Checkbox
                checked={on.includes(choice)}
                disabled={on.length === 1 && on.includes(choice)}
                onChange={e => onChange(field.choices
                  .filter(c => (c === choice ? e.target.checked : on.includes(c))).join(','))}
              />
              {choiceText(source.kind, choice)}
            </label>
          ))}
        </div>
      </Field>
    )
  }
  if (field.choices.length > 0) {
    return (
      <Field label={label}>
        <SearchableSelect
          className="w-full"
          aria-label={label}
          options={field.choices.map(choice => ({ value: choice, label: choiceText(source.kind, choice) }))}
          value={value || field.choices[0]}
          onChange={onChange}
        />
      </Field>
    )
  }
  if (source.kind === 'mcp_tool' && field.name === 'server') {
    return (
      <Field label={label}>
        <SearchableSelect
          className="w-full"
          aria-label={label}
          options={servers.map(name => ({ value: name, label: name }))}
          value={value}
          onChange={onChange}
          triggerFallback={i18nT('pages.settings.watchesSection.pick_server')}
        />
      </Field>
    )
  }
  if (source.kind === 'mcp_tool' && field.name === 'tool') {
    const listed = tools.data?.ok ? tools.data.tools : []
    const why = connectionErrorText(tools.error) ?? (tools.data?.error || null)
    return (
      <Field label={label}>
        <SearchableSelect
          className="w-full"
          aria-label={label}
          disabled={!server || tools.isLoading}
          options={listed.map(tool => ({ value: tool.name, label: tool.name, sublabel: tool.description || undefined }))}
          value={value}
          onChange={onChange}
          triggerFallback={value || i18nT('pages.settings.watchesSection.pick_tool')}
        />
        {tools.data?.ok && listed.length === 0 && (
          <div className="text-[12px] text-warn">{i18nT('pages.settings.watchesSection.no_read_only_tools')}</div>
        )}
        {/* No hand-off: what was typed so far would be lost. */}
        <ErrorNotice variant="inline" message={why} />
      </Field>
    )
  }
  const example = fieldExample(source.kind, field.name)
  return (
    <Field label={label} htmlFor={id}>
      {JSON_FIELDS.has(field.name)
        ? <Textarea id={id} className="w-full font-mono" rows={2} value={value} placeholder={example} onChange={e => onChange(e.target.value)} />
        : <Input id={id} className="w-full" value={value} placeholder={example} onChange={e => onChange(e.target.value)} />}
      {source.kind === 'command' && field.name === 'command' && (
        <div className="text-[12px] text-muted">{i18nT('pages.settings.watchesSection.command_hint')}</div>
      )}
    </Field>
  )
}

/** Where to look, whom to wake and what to ask. A test shows what is there first. */
export function NewWatchDialog({ view, onClose, onCreated }: {
  view: WatchesView
  onClose: () => void
  onCreated: () => void
}) {
  const id = useId()
  const [kind, setKind] = useState(view.sources[0]?.kind ?? '')
  // Each source keeps what was typed, so looking at another one loses nothing.
  const [typed, setTyped] = useState<Record<string, Params>>({})
  const [preset, setPreset] = useState('')
  const [more, setMore] = useState(false)
  const [name, setName] = useState('')
  const place = useTargetPick()
  const [instruction, setInstruction] = useState('')
  const [interval, setIntervalSeconds] = useState(view.default_interval_seconds)

  const source = view.sources.find(s => s.kind === kind)
  const params = typed[kind] ?? {}
  const seconds = Math.max(interval, source?.min_interval_seconds ?? 0)

  const test = useMutation({ mutationFn: () => api.testWatch({ source: kind, params: filled(params) }) })
  const outcome = useRef<HTMLDivElement>(null)
  const tested = test.isSuccess || test.isError
  useEffect(() => {
    // Optional call: jsdom has no scrollIntoView.
    if (tested) outcome.current?.scrollIntoView?.({ block: 'nearest' })
  }, [tested, test.submittedAt])
  const create = useMutation({
    mutationFn: () => api.createWatch({
      label: name.trim(),
      source: kind,
      params: filled(params),
      target: place.target,
      instruction: instruction.trim(),
      interval_seconds: seconds,
    }),
    onSuccess: () => { onCreated(); onClose() },
  })

  if (!source) return null
  const change = (next: Params) => {
    setTyped(prev => ({ ...prev, [kind]: next }))
    test.reset()
  }
  const usePreset = (chosen: string) => {
    setPreset(chosen)
    const found = view.presets.find(p => p.id === chosen)
    if (found) change({ server: params.server ?? '', ...found.params })
  }
  // A picked service fills in every path, so only its server and tool are shown at first.
  const services = kind === 'mcp_tool' ? view.presets : []
  const service = services.length > 0 ? preset : CUSTOM
  const asked = service ? source.fields : source.fields.filter(f => f.name === 'server')
  const rare = asked.filter(f => (service === CUSTOM
    ? isRareField(kind, f.name)
    : f.name !== 'server' && f.name !== 'tool'))
  const common = asked.filter(f => !rare.includes(f))
  const empty = source.fields.find(f => f.required && (params[f.name] ?? '').trim() === '')
  // Until a service is picked, its settings are not on the page.
  const missing = empty && (asked.includes(empty) ? fieldText(kind, empty) : i18nT('components.awsConsentGate.service'))
  const field = (f: WatchSourceField) => (
    <SourceField
      key={`${kind}.${f.name}`}
      source={source}
      field={f}
      params={params}
      servers={view.servers}
      onChange={value => change({ ...params, [f.name]: value })}
    />
  )
  return (
    <Modal
      open
      onClose={onClose}
      title={i18nT('pages.settings.watchesSection.new_watch')}
      maxWidth={560}
      guardAccidentalDismiss={Object.keys(filled(params)).length > 0 || instruction.trim() !== ''}
      dismissDisabled={create.isPending}
      footer={(
        <div className="flex justify-end gap-2">
          <StillNeeded field={missing} pick={place} />
          <Btn busy={test.isPending} disabled={!!missing} onClick={() => test.mutate()}>
            <Search size={13} /> {i18nT('pages.hooksPage.test')}
          </Btn>
          <Btn primary busy={create.isPending} disabled={!!missing || !place.ready} onClick={() => create.mutate()}>
            {i18nT('pages.settings.watchesSection.create')}
          </Btn>
        </div>
      )}
    >
      <div className="flex flex-col gap-4">
        <Field label={i18nT('pages.settings.watchesSection.what')}>
          <SegmentedControl
            segments={view.sources.map(s => ({ key: s.kind, label: sourceText(s) }))}
            value={kind}
            onChange={next => { setKind(next); setMore(false); test.reset() }}
            ariaLabel={i18nT('pages.settings.watchesSection.what')}
            layoutId="watch-source"
            wrap="hug"
            collapse={false}
          />
        </Field>
        {services.length > 0 && (
          <Field label={i18nT('components.awsConsentGate.service')}>
            <SearchableSelect
              className="w-full"
              aria-label={i18nT('components.awsConsentGate.service')}
              options={[
                ...services.map(p => ({ value: p.id, label: p.label, sublabel: p.server_project })),
                { value: CUSTOM, label: i18nT('pages.developer.strandsProviders.preset_custom') },
              ]}
              value={preset}
              onChange={usePreset}
              triggerFallback={i18nT('pages.settings.watchesSection.pick_service')}
            />
          </Field>
        )}
        {common.map(field)}
        {rare.length > 0 && !more && (
          <div><Btn onClick={() => setMore(true)}>{i18nT('components.markdownPanel.more_options')}</Btn></div>
        )}
        {more && rare.map(field)}
        {/* No hand-off: what was typed so far would be lost. */}
        <TargetPicker pick={place} label={i18nT('pages.settings.watchesSection.wake')} />
        <Field label={i18nT('pages.settings.watchesSection.instruction')} htmlFor={`${id}-instruction`}>
          <Textarea
            id={`${id}-instruction`}
            className="w-full"
            rows={3}
            maxLength={INSTRUCTION_MAX}
            value={instruction}
            placeholder={i18nT('pages.settings.watchesSection.instruction_example')}
            onChange={e => setInstruction(e.target.value)}
          />
        </Field>
        <Field label={i18nT('pages.settings.watchesSection.check_every')}>
          <SearchableSelect
            className="w-full"
            aria-label={i18nT('pages.settings.watchesSection.check_every')}
            options={[...new Set([...INTERVALS, view.default_interval_seconds])]
              .filter(s => s >= source.min_interval_seconds && s <= view.max_interval_seconds)
              .sort((a, b) => a - b)
              .map(s => ({ value: String(s), label: intervalText(s) }))}
            value={String(seconds)}
            onChange={value => setIntervalSeconds(Number(value))}
          />
        </Field>
        <Field label={i18nT('pages.settings.watchesSection.name_optional')} htmlFor={`${id}-name`}>
          <Input id={`${id}-name`} className="w-full" maxLength={NAME_MAX} value={name} onChange={e => setName(e.target.value)} />
        </Field>
        {/* Below the last field: brought into view, or on a short window it is under the footer. */}
        <div ref={outcome} className="empty:hidden">
          <WatchTestOutcome result={test.data} error={connectionErrorText(test.error)} />
        </div>
        {/* No hand-off: what was typed so far would be lost. */}
        <ErrorNotice title={i18nT('pages.settings.watchesSection.could_not_create')} message={connectionErrorText(create.error)} />
      </div>
    </Modal>
  )
}
