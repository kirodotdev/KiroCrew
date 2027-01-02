/** The step composer's model and effort picker: the main chat's own chip and
 *  ModelEffortDropdown, fed the step session's options and writing the step's
 *  model route.
 *
 *  The list is the step session's own (`modelOptions` on its transcript), so
 *  the menu offers only the models Kiro Agent serves that step, and the effort
 *  levels are the ones its current model takes (`effortOptions`). A pick goes
 *  to `POST …/steps/{node}/model` and applies from the step's next turn; the
 *  running turn keeps its model, as the main chat's chip says while a reply
 *  runs. Pin-to-agent, the Settings default and the visible-model shortcut are
 *  left out: they write settings for chats, not a step. */
import { useCallback, useMemo, useRef, useState } from 'react'

import type { KasStepTranscript } from '../../../api/client'
import ModelEffortDropdown from '../../ModelEffortDropdown'
import type { ModelItem } from '../../ModelDropdownList'
import { OverlayPortal } from '../../overlayRoot'
import { useAnchoredTriggerRect } from '../../../hooks/useAnchoredTriggerRect'
import { useFilteredDropdown } from '../../../hooks/useFilteredDropdown'
import { useListboxKeyboard } from '../../../hooks/useListboxKeyboard'
import { effortOffOnAuto } from '../../../lib/effort'
import { useKasSetStepModel } from './useKasWorkflows'

/** The model fields of a step's transcript the picker reads. */
type StepModelFields = Pick<KasStepTranscript, 'model' | 'effort' | 'defaultEffort' | 'modelOptions' | 'effortOptions'>

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/**
 * The chip props for the step composer's `ChatInput` and the picker's portal.
 * `chipProps` is null while there is nothing to pick from (Kiro Agent has not
 * reported the step's models) or the step cannot take another turn (`enabled`
 * false); the composer then shows the model as a label.
 */
export function useKasStepModelPicker({ workflowId, nodeId, path, slotKey, fields, enabled }: {
  workflowId: string
  nodeId: string
  /** The step instance's runtime path; the change goes to that instance. */
  path: string | null
  /** The composer's own slot key: it keys the effort slider's write ordering only. */
  slotKey: string
  fields: StepModelFields | undefined
  /** The step is running or parked, so its next turn can run on another model. */
  enabled: boolean
}) {
  const setModel = useKasSetStepModel(workflowId, nodeId, path)
  const options = fields?.modelOptions
  const models = useMemo<ModelItem[]>(
    () => (options ?? []).map(o => ({
      name: o.id,
      // A name that is only the id says nothing more, and the row shows the id anyway.
      displayName: o.name && o.name !== o.id ? o.name : undefined,
      description: o.description ?? undefined,
      rateMultiplier: o.rateMultiplier ?? undefined,
    })),
    [options],
  )
  const dd = useFilteredDropdown(models)
  const { rect, anchorTo } = useAnchoredTriggerRect(dd.open)
  const [error, setError] = useState<string | null>(null)
  const model = fields?.model ?? null
  const effort = fields?.effort ?? ''
  const hasEffort = (fields?.effortOptions?.length ?? 0) > 0

  const { setOpen } = dd
  // The chip that opened the picker, which gets the focus back from the keyboard.
  const chip = useRef<HTMLElement | null>(null)
  const { mutateAsync } = setModel
  const pickModel = useCallback((name: string) => {
    setOpen(false)
    if (name === model) return
    setError(null)
    mutateAsync({ model: name }).catch((e: unknown) => setError(errorText(e)))
  }, [setOpen, model, mutateAsync])
  // The slider owns the effort write's outcome and hands a failure to
  // `onWriteError`; the step composer draws its own notice for it.
  const writeEffort = useCallback(async (level: string) => {
    setError(null)
    const answer = await mutateAsync({ effort: level })
    return { reasoning_effort: answer.effort ?? level }
  }, [mutateAsync])
  const onWriteError = useCallback((message: string) => setError(message), [])
  const { onListKeyDown } = useListboxKeyboard({
    open: dd.open,
    dropdownRef: dd.dropdownRef,
    inputRef: dd.inputRef,
    hasFilterInput: true,
    filteredCount: dd.filtered.length,
    onEnterSingleMatch: () => { pickModel(dd.filtered[0].name); chip.current?.focus() },
    closeToTrigger: () => { setOpen(false); chip.current?.focus() },
  })

  const ready = enabled && !!model && models.length > 0
  const chipProps = ready ? {
    modelName: model,
    reasoningEffort: effort,
    // Kiro Agent reports a step with no level picked at its model's default.
    effortIsDefault: !!effort && effort === fields?.defaultEffort,
    hasEffort,
    onModelClick: (r: DOMRect, trigger?: HTMLElement) => { chip.current = trigger ?? null; anchorTo(r, trigger); setOpen(!dd.open) },
  } : null
  const portal = ready && dd.open && rect ? <OverlayPortal>
    <ModelEffortDropdown
      anchorRect={rect}
      dropdownRef={dd.dropdownRef}
      inputRef={dd.inputRef}
      onListKeyDown={onListKeyDown}
      models={dd.filtered}
      activeModel={model}
      onSelectModel={pickModel}
      filter={dd.filter}
      setFilter={dd.setFilter}
      onClose={() => setOpen(false)}
      hasEffort={hasEffort}
      // Every model but Auto takes a level on Kiro Agent: say why there is no slider.
      effortOffOnAuto={effortOffOnAuto(true, hasEffort, false, model)}
      slot={slotKey}
      currentEffort={effort}
      defaultEffort={fields?.defaultEffort ?? ''}
      effortLevelsOverride={fields?.effortOptions ?? []}
      writeEffort={writeEffort}
      onWriteError={onWriteError}
    />
  </OverlayPortal> : null
  return { chipProps, portal, error, clearError: () => setError(null) }
}
