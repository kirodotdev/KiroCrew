/**
 * A decision card after it was answered, as the chat keeps it: a record of what was asked, on
 * what evidence, every answer, and the one picked. It is the open card's face with nothing to
 * press, as tall as all of it: the chat scrolls, not the card.
 *
 * It draws the snapshot the gateway stamped on the answer's row (`meta.decisionCardFace`), since
 * the card itself is gone once it is answered. A row without one shows its text as before.
 */
import { useId, useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { Check, Trash2 } from 'lucide-react'
import { BotFace, useBots } from './BotFace'
import { DECLINED_ANSWER_ID, TYPED_ANSWER_ID, answerPictures, answeredPageQuery, answeredPictureUrl, cardImages, type BigReading, type CardChartData, type CardImage, type CardLook, type CardPage } from '../api/decisionCards'
import { useOptionalTheme } from '../hooks/useTheme'
import { PictureFace, effectInk, hasEffects, pictureGrid, pictureTile, recommendedTag, says } from './AnswerChoice'
import { pressSends } from './CardActions'
import { CardArt } from './CardFrame'
import { CardImages } from './CardImages'
import { lookOf } from './cardLook'
import { EvidenceView, Note, drawingOf, readPage, useSaidLoading } from './DecisionCardBody'
import { RIDER } from './tray/constants'

export interface AnsweredFace {
  title: string
  subtitle?: string
  owner_name: string
  answers: { id: string; label: string; effect?: string; hint?: string; recommended?: boolean; final?: boolean }[]
  chosen: string
  /** The owner's own words, for `TYPED_ANSWER_ID`. */
  reply?: string
  chart?: CardChartData
  big?: BigReading
  body_html?: string
  /** Its page is a drawing. */
  drawn?: boolean
  look?: CardLook
  /** Its real pictures: its chat keeps their files for as long as it is kept. */
  images?: CardImage[]
  /** The drawing behind the card, and its answers' pictures (`answerPictures`). */
  media?: Pick<CardPage, 'art' | 'pictures'>
  /** Its page is long, so the chat came without it: the card reads it once it is drawn. */
  page_held?: boolean
}

const text = (v: unknown) => v === undefined || typeof v === 'string'
const reading = (v: unknown) => {
  const b = v as Partial<BigReading> | null | undefined
  return b === undefined || (!!b && [b.name, b.now, b.to].every(s => typeof s === 'string'))
}
const media = (v: unknown) => {
  const m = v as { art?: unknown; pictures?: unknown } | null | undefined
  return m === undefined || (!!m && text(m.art) && (m.pictures === undefined || (!!m.pictures && typeof m.pictures === 'object' && Object.values(m.pictures).every(p => typeof p === 'string' && /^(?:data:image\/|file:)/.test(p)))))
}

/** An answer's look in a row of answers: the one picked, and the others. */
const answerLook = (picked: boolean) => `flex flex-col items-start justify-center gap-0 min-w-0 max-w-full text-left text-text ${picked ? 'border-accent bg-accent/10' : 'border-border-strong'}`

/** The answered card a user row carries, or null when it carries none this tab can draw. */
export function answeredFaceOf(meta?: Record<string, unknown> | null): AnsweredFace | null {
  const f = meta?.decisionCardFace as Partial<AnsweredFace> | null | undefined
  if (!f || typeof f !== 'object' || typeof f.title !== 'string' || typeof f.owner_name !== 'string' || typeof f.chosen !== 'string') return null
  if (!text(f.subtitle) || !text(f.body_html) || !text(f.reply) || !reading(f.big) || !media(f.media) || !Array.isArray(f.answers)) return null
  if (!f.answers.every(a => !!a && typeof a.id === 'string' && typeof a.label === 'string' && text(a.effect) && text(a.hint))) return null
  // A pick none of its answers has, such as the Later that cards had once: the row's own words say it.
  if (f.chosen !== TYPED_ANSWER_ID && f.chosen !== DECLINED_ANSWER_ID && !f.answers.some(a => a.id === f.chosen)) return null
  return f as AnsweredFace
}

interface AnsweredCardProps { face: AnsweredFace; meta?: Record<string, unknown>; ts?: string; slotKey?: string | null }

export function AnsweredCard(props: AnsweredCardProps) {
  return props.face.chosen === DECLINED_ANSWER_ID ? <NotAnswered title={props.face.title} /> : <Answered {...props} />
}

/** A card the owner would not answer: one line, since there is no answer to show. */
function NotAnswered({ title }: { title: string }) {
  const { t } = useTranslation()
  return (
    <p data-testid="decision-card-not-answered" className="px-3.5 py-2 text-[13px] text-muted break-words">
      <Trash2 size={14} className="lucide-inline mr-1.5" aria-hidden />
      {t('decisionCards.not_answered', { title })}
    </p>
  )
}

function Answered({ face, meta, ts, slotKey }: AnsweredCardProps) {
  const { t } = useTranslation()
  const titleId = useId()
  const mid = typeof meta?.mid === 'string' ? meta.mid : undefined
  const cardId = typeof meta?.decisionCardId === 'string' ? meta.decisionCardId : ''
  const held = face.page_held === true && !!slotKey && !!cardId
  const read = useQuery({ ...answeredPageQuery({ slot: slotKey ?? '', cardId, mid, ts }), enabled: held })
  const loading = useSaidLoading(held && read.isPending)
  const asked = { owner_name: face.owner_name, slot: slotKey }, bot = useBots([asked])(asked)
  const rows = hasEffects(face.answers)
  const page = face.body_html ?? read.data?.html
  const art = face.media?.art ?? read.data?.art
  // A page that shows the chat without naming it, as a chat on another machine, has no address for them.
  const pictureUrl = slotKey ? answeredPictureUrl(slotKey) : undefined
  const pictures = answerPictures(face.media?.pictures, pictureUrl ?? (() => '')) ?? read.data?.pictures
  const images = cardImages(face.images)
  const drawing = drawingOf(face)
  const own = lookOf(face) !== null, dark = useOptionalTheme()?.theme === 'dark'
  // A dark palette draws `text-accent` in its own accent, whatever the card's is.
  const tick = own ? 'text-[color:var(--accent)]' : 'text-accent'
  const { note, checked } = useMemo(() => readPage(face, page), [face, page])
  const said = note && page !== undefined && <Note page={page} timeUp={checked !== undefined} />
  // As on the open card: a note stands over answers that were picked, and under two that were buttons.
  const press = !pictures && pressSends(face.answers)
  return (
    <div role="group" aria-labelledby={titleId} data-testid="decision-card-answered" className="relative isolate rounded-[inherit] flex flex-col gap-2 px-4 pt-3 pb-3.5">
      <CardArt art={art} />
      {/* A card in its own colours keeps them in a dark dashboard, one tenth darker. */}
      {own && dark && <div aria-hidden data-testid="decision-card-shade" className="absolute inset-0 z-[1] rounded-[inherit] bg-black/10 pointer-events-none" />}
      {/* Over the shade, as in the tray: it stands half outside the card, and the shade would darken the other half. */}
      <div data-testid="decision-card-rider" className="absolute z-[2]" style={{ left: RIDER.openLeft, top: RIDER.openTop, width: RIDER.openSize, height: RIDER.openSize }}>
        <BotFace bot={bot} size={RIDER.openSize} className="!w-full !h-full" />
      </div>
      <div className="flex gap-3 justify-between pl-[34px] text-[12px] text-muted">
        <span className="truncate">{t('decisionCards.from_bot', { name: bot.name })}</span>
        {loading
          ? <span role="status" className="shrink-0">{t('decisionCards.loading_details')}</span>
          : checked && <span data-testid="decision-card-checked" className="shrink-0">{checked}</span>}
      </div>
      <div className="flex flex-col gap-0.5 pb-1">
        <h3 id={titleId} className="text-[20px] leading-[1.25] font-semibold text-text break-words font-[family-name:var(--card-title-font,inherit)]">{face.title}</h3>
        {face.subtitle && <p className="text-[14px] leading-[1.45] text-muted break-words">{face.subtitle}</p>}
      </div>
      {images.length > 0 && <CardImages images={images} src={pictureUrl} title={face.title} />}
      {!note && (page || face.chart || face.big || read.isError) && (
        <EvidenceView page={page} isError={read.isError} picture={face.chart} big={face.big} drawing={drawing} own={own} timeUp={checked !== undefined} inPage />
      )}
      {!press && said}
      <ul className={pictures ? pictureGrid(face.answers.length) : rows ? 'flex flex-col rounded-[10px] border border-border-strong bg-card' : 'flex flex-wrap gap-2'}>
        {face.answers.map(a => {
          const picked = a.id === face.chosen
          return pictures ? (
            <li key={a.id} data-chosen={picked ? '' : undefined} className={`text-[13px] border ${pictureTile(picked)}`}>
              <PictureFace
                src={pictures[a.id]}
                name={(
                  <span className="flex flex-wrap items-center gap-x-2 max-w-full min-w-0">
                    <span className="max-w-full break-words font-semibold">{picked && <Check className={`lucide-inline ${tick} mr-1`} aria-hidden />}{a.label}</span>
                    {picked && <span className="text-[11px] text-text">{t('decisionCards.chosen')}</span>}
                  </span>
                )}
                hint={says(a)}
                tag={a.recommended === true && <span className={recommendedTag}>{t('decisionCards.recommended')}</span>}
              />
            </li>
          ) : rows ? (
            <li key={a.id} data-chosen={picked ? '' : undefined} className={`flex items-start gap-2.5 px-3 py-2 min-w-0 text-[13px] text-text first:rounded-t-[9px] last:rounded-b-[9px] not-first:border-t not-first:border-border ${picked ? 'bg-accent/10 shadow-[inset_3px_0_0_var(--accent)]' : ''}`}>
              {/* The check stands where the open card's round mark stood, and its place is kept for the others. */}
              <span aria-hidden className="flex-none w-[14px] h-[14px] mt-[3px]">{picked && <Check size={14} className={tick} />}</span>
              <span className={a.effect ? 'flex flex-col min-w-0' : 'flex flex-1 flex-wrap items-baseline justify-between gap-x-3 min-w-0'}>
                <span className="flex flex-wrap items-center gap-x-2 max-w-full min-w-0">
                  <span className="max-w-full break-words font-semibold">{a.label}</span>
                  {picked && <span className="text-[11px] text-text">{t('decisionCards.chosen')}</span>}
                  {a.recommended === true && <span className={recommendedTag}>{t('decisionCards.recommended')}</span>}
                </span>
                {says(a) && <span data-testid="decision-answer-effect" className={`${effectInk} break-words`}>{says(a)}</span>}
              </span>
            </li>
          ) : (
            <li key={a.id} data-chosen={picked ? '' : undefined} className={`rounded-md border px-2.5 py-1 text-[13px] ${answerLook(picked)}`}>
              <span className="max-w-full break-words">
                {picked && <Check className={`lucide-inline ${tick} mr-1`} aria-hidden />}
                {a.label}
              </span>
              {picked
                ? <span className="text-[11px] text-text">{t('decisionCards.chosen')}{a.recommended === true && ` · ${t('decisionCards.recommended')}`}</span>
                : a.recommended === true && <span className="text-[11px] text-muted">{t('decisionCards.recommended')}</span>}
            </li>
          )
        })}
      </ul>
      {press && said}
      {face.chosen === TYPED_ANSWER_ID && (
        <div data-chosen="" data-testid="decision-card-reply" className="rounded-md border border-accent bg-accent/10 px-2.5 py-1.5">
          <div className="text-[11px] text-text"><Check className={`lucide-inline ${tick} mr-1`} aria-hidden />{t('decisionCards.your_reply')}</div>
          <p className="text-[14px] text-text whitespace-pre-wrap [overflow-wrap:anywhere]">{face.reply}</p>
        </div>
      )}
    </div>
  )
}
