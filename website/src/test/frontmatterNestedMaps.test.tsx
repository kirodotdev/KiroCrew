/**
 * Nested YAML maps in a preview's frontmatter (#22792). A DESIGN.md-style file
 * keeps its whole design system in front matter as maps nested two to three
 * levels deep (`colors`, `typography.<token>.fontSize`,
 * `components.<name>.backgroundColor`). The strip must keep each level's
 * indentation and give every line its own source position. It must not flatten
 * a map, print `[object Object]`, or leave the file unsplit.
 */
import { describe, it, expect } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { splitFrontmatter } from '../components/markdown/frontmatter'
import { FrontmatterCard } from '../components/markdown/FrontmatterCard'
import '../i18n/all'

const DESIGN_MD = [
  '---', // 1
  'version: alpha', // 2
  'name: Heritage', // 3
  'colors:', // 4
  '  primary: "#1A1C1E"', // 5
  '  tertiary: "#B8422E"', // 6
  'typography:', // 7
  '  h1:', // 8
  '    fontFamily: Public Sans', // 9
  '    fontSize: 3rem', // 10
  '  body-md:', // 11
  '    fontFamily: Public Sans', // 12
  '    fontSize: 1rem', // 13
  'components:', // 14
  '  button-primary:', // 15
  '    backgroundColor: "{colors.tertiary}"', // 16
  '    states:', // 17
  '      hover:', // 18
  '        backgroundColor: "{colors.primary}"', // 19
  '---', // 20
  '# Heritage', // 21
  '',
  'Body.',
].join('\n')

describe('nested frontmatter maps', () => {
  it('splits a DESIGN.md block and keeps each map as dedented rows with their own positions', () => {
    const r = splitFrontmatter(DESIGN_MD)
    expect(r.hasFrontmatter).toBe(true)
    expect(r.entries.map((e) => e.key)).toEqual(['version', 'name', 'colors', 'typography', 'components'])

    const colors = r.entries.find((e) => e.key === 'colors')!
    expect(colors.lines).toEqual([
      { text: 'primary: "#1A1C1E"', sourcepos: '5:3-5:21' },
      { text: 'tertiary: "#B8422E"', sourcepos: '6:3-6:22' },
    ])

    const typography = r.entries.find((e) => e.key === 'typography')!
    expect(typography.lines!.map((l) => l.text)).toEqual([
      'h1:',
      '  fontFamily: Public Sans',
      '  fontSize: 3rem',
      'body-md:',
      '  fontFamily: Public Sans',
      '  fontSize: 1rem',
    ])
    // The row for `fontSize` under h1 points at its own line, not the first line that repeats its text.
    expect(typography.lines![2].sourcepos).toBe('10:5-10:19')

    // Three levels under `components`, the deepest leaf on line 19.
    const components = r.entries.find((e) => e.key === 'components')!
    expect(components.lines!.map((l) => l.text)).toEqual([
      'button-primary:',
      '  backgroundColor: "{colors.tertiary}"',
      '  states:',
      '    hover:',
      '      backgroundColor: "{colors.primary}"',
    ])
    expect(components.lines![4].sourcepos).toBe('19:9-19:44')
  })

  it('leaves a scalar entry without rows and keeps the body line-aligned', () => {
    const r = splitFrontmatter(DESIGN_MD)
    expect(r.entries[0].lines).toBeUndefined()
    expect(r.body.split('\n')[20]).toBe('# Heritage')
  })

  it('renders each nested row with its indentation and position, never [object Object]', () => {
    const r = splitFrontmatter(DESIGN_MD)
    render(<FrontmatterCard entries={r.entries} />)
    const strip = screen.getByTestId('md-frontmatter')
    expect(strip.textContent).not.toContain('[object Object]')
    const rows = within(strip).getAllByTestId('md-frontmatter-row')
    // 2 colors + 6 typography + 5 components rows.
    expect(rows).toHaveLength(13)
    const deepest = rows.find((row) => row.getAttribute('data-sourcepos') === '19:9-19:44')!
    expect(deepest.textContent).toBe('      backgroundColor: "{colors.primary}"')
    expect(rows[0].textContent).toBe('primary: "#1A1C1E"')
    expect(within(strip).getByText('colors')).toBeTruthy()
  })
})
