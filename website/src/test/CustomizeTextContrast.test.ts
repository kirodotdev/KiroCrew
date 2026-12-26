/** The Customize lists' small text stays readable.
 *
 *  The "no match" lines (12px italic), the empty-folder line and the skill
 *  row's "loaded by" line (10px) were dimmed with `text-muted/70`, about
 *  3.3:1 on the light theme and under the 4.5:1 that WCAG 1.4.3 asks of text
 *  this small. Hierarchy comes from size and style, not opacity, so each uses
 *  full `text-muted`. These panes need a populated store and a typed filter to
 *  reach, so the check reads the line that renders each message.
 */

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const SRC = resolve(__dirname, '..')

const LINES: ReadonlyArray<readonly [file: string, key: string]> = [
  ['pages/overview/SkillsTab.tsx', 'skillsTab.no_skills_match_query'],
  ['pages/overview/SkillsTab.tsx', 'skillsTab.loaded_by_agents'],
  ['pages/overview/PromptsTab.tsx', 'promptsTab.no_prompts_match_query'],
  ['pages/overview/SteeringTab.tsx', 'steeringTab.no_files_match_query'],
  ['pages/overview/AgentTemplatesTab.tsx', 'agentTemplatesTab.no_match'],
  ['components/SkillDirectoryBrowser.tsx', 'skillDirectoryBrowser.empty_skill_folder'],
]

describe('Customize list text contrast', () => {
  it.each(LINES)('%s draws the %s line at full strength', (file, key) => {
    const lines = readFileSync(resolve(SRC, file), 'utf8').split('\n')
    const at = lines.findIndex(line => line.includes(`.${key}'`))
    expect(at, `${key} is rendered in ${file}`).toBeGreaterThanOrEqual(0)
    // The class sits on the element's opening line, at or just above the message.
    const window = lines.slice(Math.max(0, at - 2), at + 1).join('\n')
    expect(window).toContain('text-muted')
    expect(window).not.toMatch(/text-muted\/\d/)
  })
})
