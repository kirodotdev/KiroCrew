/**
 * An open card's answers as one choice. Answers with pictures stand side by side, each picture
 * over its name. When its Bot said what an answer does (`effect`) or how it differs (`hint`), the
 * answers stand one under another, each over its words, so they are compared where they are
 * picked; else they are chips in a row.
 */
import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Btn } from '../components/ui'
import { RadioChipGroup, radioChip } from '../components/RadioChipGroup'
import type { CardPage, DecisionAnswer } from '../api/decisionCards'

/** The small texts' colors: mixed toward the strong text, so they read at 4.5:1 on a picked answer in every theme (`answerContrast.test.ts`). */
export const recommendedInk = 'text-[color-mix(in_srgb,var(--ok-text)_50%,var(--text-strong))]'
export const effectInk = 'text-[color-mix(in_srgb,var(--muted)_85%,var(--text-strong))]'
/** "Recommended" beside an answer that says what it does. */
export const recommendedTag = `text-[11px] leading-[1.5] px-1.5 rounded-[4px] bg-ok-subtle ${recommendedInk}`

type Said = Pick<DecisionAnswer, 'effect' | 'hint'>
/** The words an answer has beside its name. */
export const says = (a: Said) => a.effect || a.hint
export const hasEffects = (answers: readonly Said[]) => answers.some(a => !!says(a))

/** Three pictures stand in a row; two or four stand two by two. */
export const pictureGrid = (n: number) => `grid gap-2 shrink-0 ${n === 3 ? 'grid-cols-3' : 'grid-cols-2'}`
/** A picture's tile: the one picked has a frame of the accent. */
export const pictureTile = (on: boolean) => `relative flex flex-col items-stretch justify-start gap-0 p-0 min-w-0 overflow-hidden rounded-[10px] text-left text-text bg-card ${on ? 'border-accent shadow-[0_0_0_1.5px_var(--accent)]' : 'border-border-strong'}`

/** An answer's picture, whole in a 4:3 room, over its name and its few words. An image: nothing in it runs or loads. */
export function PictureFace({ src, name, hint, tag }: { src?: string; name: ReactNode; hint?: string; tag?: ReactNode }) {
  return (
    <>
      {/* Its room stands before the picture comes, so the card opens at its full height. The answer's name says what it shows. */}
      <span className="relative block w-full aspect-[4/3] bg-bg-hover">
        {src && <img src={src} alt="" draggable={false} className="absolute inset-0 w-full h-full object-contain select-none" />}
      </span>
      {/* On the card's ground, not on the picture: the tag's own tint is see-through. */}
      {tag && <span className="absolute top-1.5 left-1.5 flex max-w-[calc(100%-12px)] rounded-[4px] bg-card">{tag}</span>}
      <span className="flex flex-col px-2 py-1.5 min-w-0 whitespace-normal">
        {name}
        {hint && <span data-testid="decision-answer-effect" className={`${effectInk} text-[12px] break-words`}>{hint}</span>}
      </span>
    </>
  )
}

export function AnswerChoice({ answers, pictures, chosen, titleId, onPick }: {
  answers: DecisionAnswer[]
  /** The answers' pictures, by id, once the card's page is read. */
  pictures?: CardPage['pictures']
  chosen?: string
  titleId: string
  onPick: (id: string) => void
}) {
  const { t } = useTranslation()
  if (answers.some(a => a.has_picture)) {
    return (
      <RadioChipGroup ariaLabelledBy={titleId} className={pictureGrid(answers.length)}>
        {answers.map(a => {
          const on = a.id === chosen
          return (
            <Btn key={a.id} type="button" {...radioChip(on)} onClick={() => onPick(a.id)} className={`${pictureTile(on)} ${on ? '' : 'hover:border-accent'}`}>
              <PictureFace
                src={pictures?.[a.id]}
                name={<span data-testid="decision-answer-name" className="font-semibold break-words">{a.label}</span>}
                hint={says(a)}
                tag={a.recommended === true && <span data-decision-recommended="" className={recommendedTag}>{t('decisionCards.recommended')}</span>}
              />
            </Btn>
          )
        })}
      </RadioChipGroup>
    )
  }
  const rows = hasEffects(answers)
  return (
    <RadioChipGroup ariaLabelledBy={titleId} className={rows ? 'flex flex-col shrink-0 rounded-[10px] border border-border-strong bg-card' : 'flex flex-wrap gap-2 shrink-0'}>
      {answers.map(a => {
        const on = a.id === chosen
        // The badge follows the name on its line, and goes under it when there is no room: it never squeezes the name.
        const name = (
          <span className="flex flex-wrap items-center gap-x-2 max-w-full min-w-0">
            {/* A picked chip's name is bold: every chip keeps the room of its bold name, so a pick moves none of them. */}
            <span className="grid max-w-full min-w-0 [&>span]:[grid-area:1/1]">
              {!rows && <span aria-hidden data-words={a.label} className="invisible max-w-full break-words font-semibold before:content-[attr(data-words)]" />}
              <span data-testid="decision-answer-name" className={`max-w-full break-words ${rows || on ? 'font-semibold' : ''}`}>{a.label}</span>
            </span>
            {a.recommended === true && <span data-decision-recommended="" className={rows ? recommendedTag : `text-[11px] leading-[1.5] ${recommendedInk}`}>{t('decisionCards.recommended')}</span>}
          </span>
        )
        return (
          <Btn
            key={a.id}
            type="button"
            {...radioChip(on)}
            onClick={() => onPick(a.id)}
            className={rows
              ? `items-start gap-2.5 px-3 py-2 min-w-0 text-left text-text border-0 rounded-none first:rounded-t-[9px] last:rounded-b-[9px] not-first:border-t not-first:border-border active:scale-100 ${on ? 'bg-accent/10 hover:bg-accent/10 shadow-[inset_3px_0_0_var(--accent)]' : ''}`
              : `min-w-0 max-w-full px-3 py-1.5 text-left text-text bg-card ${on ? 'border-accent bg-accent/10' : 'border-border-strong hover:border-accent'}`}
          >
            {rows ? (
              <>
                <span aria-hidden className={`flex-none w-[14px] h-[14px] mt-[3px] rounded-full ${on ? 'border-[4px] border-accent' : 'border border-muted'}`} />
                {/* A few words stand at the row's end; a sentence stands under the name. */}
                <span className={a.effect ? 'flex flex-col min-w-0' : 'flex flex-1 flex-wrap items-baseline justify-between gap-x-3 min-w-0'}>
                  {name}
                  {says(a) && <span data-testid="decision-answer-effect" className={`${effectInk} break-words`}>{says(a)}</span>}
                </span>
              </>
            ) : name}
          </Btn>
        )
      })}
    </RadioChipGroup>
  )
}
