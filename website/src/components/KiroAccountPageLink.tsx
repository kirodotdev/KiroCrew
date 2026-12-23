import type { ReactNode } from 'react'
import { ExternalLink } from 'lucide-react'

const KIRO_ACCOUNT_URL = 'https://app.kiro.dev/settings/account'

/** A link to Kiro's account and plan page, where the plan and add-on credits are managed;
 *  *section* opens it at that part of the page. */
export default function KiroAccountPageLink({ children, section }: { children: ReactNode; section?: 'upgrade' }) {
  return (
    <a
      href={section ? `${KIRO_ACCOUNT_URL}#${section}` : KIRO_ACCOUNT_URL}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1 text-[12px] text-accent hover:underline pointer-coarse:py-2"
    >
      {children} <ExternalLink className="lucide-inline" />
    </a>
  )
}
