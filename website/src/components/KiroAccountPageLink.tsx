import { ExternalLink } from 'lucide-react'

const KIRO_ACCOUNT_URL = 'https://app.kiro.dev/settings/account'

/** A link to Kiro's account and plan page, where the plan and add-on credits are managed;
 *  *section* opens it at that part of the page. */
export default function KiroAccountPageLink({ children, section }: { children: string; section?: 'upgrade' }) {
  // The icon stays on the last word's line: alone on a line it reads as a button of its own.
  const lastWord = children.lastIndexOf(' ') + 1
  return (
    <a
      href={section ? `${KIRO_ACCOUNT_URL}#${section}` : KIRO_ACCOUNT_URL}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-block text-[12px] text-accent hover:underline pointer-coarse:py-2"
    >
      {children.slice(0, lastWord)}
      <span className="whitespace-nowrap">{children.slice(lastWord)} <ExternalLink className="lucide-inline" /></span>
    </a>
  )
}
