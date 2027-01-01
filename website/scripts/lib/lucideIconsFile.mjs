/**
 * The Lucide icon data an `<mcwidget>` frame inlines, as one JSON file for the
 * `widgets` skill's lint (`builtin_skills/widgets/scripts/lint.py`).
 *
 * The chat frame swaps `<i data-lucide="name">` for the icon's SVG while it builds
 * the document (src/lib/widgetIcons.ts). The lint draws a widget on an installed
 * package, with no Node and no web app source, so the build writes the same data
 * out: each icon's kebab name (its module file in lucide-react) mapped to the path
 * list `iconNodeFor` reads from the component. src/test/lucideIconsFile.test.ts
 * pins every entry to what `iconNodeFor` returns.
 */

/**
 * @param {Readonly<Record<string, unknown>>} icons lucide-react's `icons` export
 * @param {Map<string, { file: string }>} exportMap the barrel's name map (lucideExportMap)
 * @returns {string} `{"kebab-name": [[tag, attrs], ...], ...}`, sorted by name
 */
export function lucideIconsFile(icons, exportMap) {
  const out = {}
  for (const [pascal, component] of Object.entries(icons)) {
    const entry = exportMap.get(pascal)
    const node = component?.render?.({}, null)?.props?.iconNode
    if (!entry || !Array.isArray(node)) continue
    const name = entry.file.replace(/^icons\//, '').replace(/\.js$/, '')
    out[name] = node.map(([tag, attrs]) => {
      const kept = {}
      for (const [key, value] of Object.entries(attrs)) if (key !== 'key') kept[key] = String(value)
      return [tag, kept]
    })
  }
  const sorted = {}
  for (const name of Object.keys(out).sort()) sorted[name] = out[name]
  return JSON.stringify(sorted)
}
