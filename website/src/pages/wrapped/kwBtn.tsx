import type { ButtonHTMLAttributes } from 'react'
import { Btn } from '../../components/ui'

/** Btn's own surface switched off, so each control keeps the kw-* look in
 *  wrapped.css. Its fill comes from `--kw-bg` in both states, so Btn's hover
 *  fill cannot paint over it (a hover utility outranks a single kw class). */
const KW_BTN = 'inline-block gap-0 p-0 rounded-none border-0 text-inherit text-[length:inherit] font-[family-name:inherit] '
  + 'bg-(--kw-bg) hover:bg-(--kw-bg) transition-none active:scale-100 disabled:opacity-100 disabled:cursor-default'

export function KwBtn({ className, ...rest }: ButtonHTMLAttributes<HTMLButtonElement>) {
  return <Btn type="button" {...rest} className={`${KW_BTN} ${className ?? ''}`} />
}
