/**
 * The form controls of an app's owner-only ceiling (`ownerCeilings` in `app.json`), one per
 * declared field type, and the conversion between what the gateway stores and what the form
 * edits. The labels, help lines and choice names are the app's own text from its manifest,
 * shown as written; only the controls' own words come from the catalog.
 *
 * Empty is spelled the way the gateway stores it (`apps/owner_ceiling_shape.py`): an empty
 * choice, choice list, text or name and value list leaves its key out, and a list with no
 * rows is `[]`. Text is sent exactly as entered: the gateway is the one place that trims
 * it, so a value the page shows unchanged is saved back byte for byte. Name and value rows
 * that cannot become one object as entered (two rows with one name, a value with no name)
 * stop the save with a {@link CeilingFormProblem} instead of losing a row.
 */
import { Btn, Checkbox, Input } from '../components/ui'
import type { AppOwnerCeilingField } from '../api/client/apps'
import { i18nT } from '../i18n/t'

/** What the form holds for one field while the owner edits it. */
export type CeilingFormValue = string | string[] | [string, string][] | CeilingFormRow[]
export type CeilingFormRow = Record<string, CeilingFormValue>

/** The form's value for *field*, from the stored *value* (absent when undefined). */
export function toForm(field: AppOwnerCeilingField, value: unknown): CeilingFormValue {
  switch (field.type) {
    case 'choice':
    case 'text':
      return typeof value === 'string' ? value : ''
    case 'choices':
      return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : []
    case 'pairs':
      return value && typeof value === 'object' && !Array.isArray(value)
        ? Object.entries(value as Record<string, unknown>).map(([k, v]) => [k, typeof v === 'string' ? v : ''] as [string, string])
        : []
    case 'list':
      return Array.isArray(value) ? value.map(row => toFormRow(field.fields ?? [], row)) : []
  }
}

export function toFormRow(fields: AppOwnerCeilingField[], row: unknown): CeilingFormRow {
  const source = row && typeof row === 'object' && !Array.isArray(row) ? (row as Record<string, unknown>) : {}
  return Object.fromEntries(fields.map(f => [f.key, toForm(f, source[f.key])]))
}

/**
 * Python's `str.strip()` set (`str.isspace()`), the gateway's trim. Used only to judge a
 * name row the way the gateway will, never to change what is sent.
 */
const GATEWAY_SPACE = '\t\n\v\f\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000'
const GATEWAY_TRIM = new RegExp(`^[${GATEWAY_SPACE}]+|[${GATEWAY_SPACE}]+$`, 'g')
const gatewayTrim = (text: string) => text.replace(GATEWAY_TRIM, '')

/** A form the page does not send as it stands; the message says what to change. */
export class CeilingFormProblem extends Error {}

const isPairRow = (row: unknown): row is [string, string] =>
  Array.isArray(row) && row.length === 2 && typeof row[0] === 'string' && typeof row[1] === 'string'
const isFormRow = (row: unknown): row is CeilingFormRow =>
  Boolean(row) && typeof row === 'object' && !Array.isArray(row)

/**
 * *value* when it already has *field*'s form shape, else the field's empty form value: a
 * draft made for an older declaration of the same file never reaches a control as the
 * wrong shape.
 */
export function formValueFor(field: AppOwnerCeilingField, value: unknown): CeilingFormValue {
  switch (field.type) {
    case 'choice':
    case 'text':
      return typeof value === 'string' ? value : ''
    case 'choices':
      return Array.isArray(value) && value.every(v => typeof v === 'string') ? (value as string[]) : []
    case 'pairs':
      return Array.isArray(value) && value.every(isPairRow) ? (value as [string, string][]) : []
    case 'list':
      return Array.isArray(value) && value.every(isFormRow) ? (value as CeilingFormRow[]) : []
  }
}

/** The stored value for *field*, or `undefined` when the field is left empty. */
export function toWire(field: AppOwnerCeilingField, raw: unknown): unknown {
  const value = formValueFor(field, raw)
  switch (field.type) {
    case 'choice':
    case 'text':
      return value === '' ? undefined : value
    case 'choices':
      return (value as string[]).length ? value : undefined
    case 'pairs': {
      const pairs = new Map<string, string>()
      const seen = new Set<string>()
      for (const [name, text] of value as [string, string][]) {
        // Judged as the gateway will store them, sent as entered.
        const stored = gatewayTrim(name)
        if (!stored && !gatewayTrim(text)) continue
        if (!stored) throw new CeilingFormProblem(i18nT('pages.appDetailPage.owner_ceilings_pair_unnamed', { label: field.label }))
        if (seen.has(stored)) throw new CeilingFormProblem(i18nT('pages.appDetailPage.owner_ceilings_pair_duplicate', { label: field.label, name: stored }))
        seen.add(stored)
        pairs.set(name, text)
      }
      return pairs.size ? Object.fromEntries(pairs) : undefined
    }
    case 'list':
      return (value as CeilingFormRow[]).map(row => toWireRow(field.fields ?? [], row))
  }
}

export function toWireRow(fields: AppOwnerCeilingField[], row: CeilingFormRow): Record<string, unknown> {
  const wire: Record<string, unknown> = {}
  for (const f of fields) {
    const value = toWire(f, row[f.key])
    if (value !== undefined) wire[f.key] = value
  }
  return wire
}

function FieldHeader({ field, htmlFor }: { field: AppOwnerCeilingField; htmlFor?: string }) {
  return (
    <div className="grid gap-0.5">
      {htmlFor ? (
        <label htmlFor={htmlFor} className="text-[13px] font-medium text-text">{field.label}</label>
      ) : (
        <span className="text-[13px] font-medium text-text">{field.label}</span>
      )}
      {field.required && <span className="text-[11px] text-muted">{i18nT('pages.appDetailPage.owner_ceilings_required')}</span>}
      {field.help && <span className="text-[12px] text-muted">{field.help}</span>}
    </div>
  )
}

interface FieldProps {
  field: AppOwnerCeilingField
  value: unknown
  onChange: (value: CeilingFormValue) => void
  /** A page-unique id prefix for this field's controls. */
  id: string
  disabled: boolean
}

function ChoiceField({ field, value, onChange, id, disabled }: FieldProps) {
  const options = [
    ...(field.required ? [] : [{ value: '', label: i18nT('pages.appDetailPage.owner_ceilings_not_set') }]),
    ...(field.choices ?? []),
  ]
  return (
    <fieldset className="grid gap-1" disabled={disabled}>
      <legend className="contents"><FieldHeader field={field} /></legend>
      {options.map(choice => (
        <label key={choice.value} className="flex items-center gap-2 text-[13px] text-text cursor-pointer select-none">
          <input type="radio" name={id} value={choice.value} aria-label={choice.label} checked={value === choice.value} onChange={() => onChange(choice.value)} style={{ accentColor: 'var(--accent)' }} />
          <span>{choice.label}</span>
        </label>
      ))}
    </fieldset>
  )
}

function ChoicesField({ field, value, onChange, disabled }: FieldProps) {
  const ticked = value as string[]
  return (
    <fieldset className="grid gap-1" disabled={disabled}>
      <legend className="contents"><FieldHeader field={field} /></legend>
      {(field.choices ?? []).map(choice => (
        <label key={choice.value} className="flex items-center gap-2 text-[13px] text-text cursor-pointer select-none">
          <Checkbox
            checked={ticked.includes(choice.value)}
            onChange={() => onChange(ticked.includes(choice.value) ? ticked.filter(v => v !== choice.value) : [...ticked, choice.value])}
          />
          <span>{choice.label}</span>
        </label>
      ))}
    </fieldset>
  )
}

function TextField({ field, value, onChange, id, disabled }: FieldProps) {
  return (
    <div className="grid gap-1">
      <FieldHeader field={field} htmlFor={id} />
      <Input id={id} value={value as string} maxLength={field.maxLength} disabled={disabled} onChange={e => onChange(e.target.value)} />
    </div>
  )
}

function PairsField({ field, value, onChange, id, disabled }: FieldProps) {
  const rows = value as [string, string][]
  const set = (index: number, slot: 0 | 1, text: string) =>
    onChange(rows.map((row, i) => (i === index ? ((slot === 0 ? [text, row[1]] : [row[0], text]) as [string, string]) : row)))
  return (
    <fieldset className="grid gap-1" disabled={disabled}>
      <legend className="contents"><FieldHeader field={field} /></legend>
      {rows.map((row, index) => (
        <div key={index} className="flex flex-wrap items-center gap-2">
          <Input aria-label={i18nT('pages.appDetailPage.owner_ceilings_pair_name')} placeholder={i18nT('pages.appDetailPage.owner_ceilings_pair_name')} value={row[0]} onChange={e => set(index, 0, e.target.value)} id={`${id}-${index}-name`} />
          <Input aria-label={i18nT('pages.appDetailPage.owner_ceilings_pair_value')} placeholder={i18nT('pages.appDetailPage.owner_ceilings_pair_value')} value={row[1]} onChange={e => set(index, 1, e.target.value)} id={`${id}-${index}-value`} />
          <Btn onClick={() => onChange(rows.filter((_, i) => i !== index))}>{i18nT('pages.appDetailPage.owner_ceilings_remove')}</Btn>
        </div>
      ))}
      <div>
        <Btn onClick={() => onChange([...rows, ['', '']])} disabled={disabled || rows.length >= (field.maxItems ?? 0)}>
          {i18nT('pages.appDetailPage.owner_ceilings_add')}
        </Btn>
      </div>
    </fieldset>
  )
}

function ListField({ field, value, onChange, id, disabled }: FieldProps) {
  const rows = value as CeilingFormRow[]
  const fields = field.fields ?? []
  return (
    <fieldset className="grid gap-2" disabled={disabled}>
      <legend className="contents"><FieldHeader field={field} /></legend>
      {rows.length === 0 && <div className="text-[12px] text-muted">{i18nT('pages.appDetailPage.owner_ceilings_no_rows')}</div>}
      {rows.map((row, index) => (
        <div key={index} className="grid gap-2 rounded-md border border-border p-2" data-testid="owner-ceiling-row">
          {fields.map(sub => (
            <CeilingField
              key={sub.key}
              field={sub}
              value={row[sub.key]}
              id={`${id}-${index}-${sub.key}`}
              disabled={disabled}
              onChange={next => onChange(rows.map((r, i) => (i === index ? { ...r, [sub.key]: next } : r)))}
            />
          ))}
          <div>
            <Btn onClick={() => onChange(rows.filter((_, i) => i !== index))}>{i18nT('pages.appDetailPage.owner_ceilings_remove_row')}</Btn>
          </div>
        </div>
      ))}
      <div>
        <Btn onClick={() => onChange([...rows, toFormRow(fields, {})])} disabled={disabled || rows.length >= (field.maxItems ?? 0)}>
          {i18nT('pages.appDetailPage.owner_ceilings_add_row')}
        </Btn>
      </div>
    </fieldset>
  )
}

/** The control for one declared field, given its value in the field's own form shape. */
export function CeilingField(props: FieldProps) {
  const shaped = { ...props, value: formValueFor(props.field, props.value) }
  switch (props.field.type) {
    case 'choice':
      return <ChoiceField {...shaped} />
    case 'choices':
      return <ChoicesField {...shaped} />
    case 'text':
      return <TextField {...shaped} />
    case 'pairs':
      return <PairsField {...shaped} />
    case 'list':
      return <ListField {...shaped} />
  }
}
