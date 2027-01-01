import { describe, it, expect } from 'vitest'
import { BookOpen, File, FileCode, FileJson, FileKey, FileSpreadsheet, FileText, Image, Package, Paintbrush, Presentation, Settings, Terminal } from 'lucide-react'
import { fileIcon } from '../utils/fileIcons'

/**
 * Object.prototype keys that survive `fileExtension`'s lowercasing and so reach the
 * lookup tables verbatim. (`toString`, `valueOf`, `hasOwnProperty` … lowercase to
 * non-keys and are neutralised before the lookup; these two are not.)
 */
const PROTOTYPE_KEY_EXTENSIONS = ['__proto__', 'constructor']

describe('fileIcon', () => {
  it('returns FileCode for code extensions', () => {
    expect(fileIcon('foo.ts')).toBe(FileCode)
    expect(fileIcon('foo.tsx')).toBe(FileCode)
    expect(fileIcon('foo.js')).toBe(FileCode)
    expect(fileIcon('foo.py')).toBe(FileCode)
    expect(fileIcon('foo.rs')).toBe(FileCode)
    expect(fileIcon('foo.go')).toBe(FileCode)
    expect(fileIcon('foo.java')).toBe(FileCode)
    expect(fileIcon('foo.kt')).toBe(FileCode)
    expect(fileIcon('foo.cpp')).toBe(FileCode)
  })

  it('returns FileJson only for json (not for yaml)', () => {
    expect(fileIcon('config.json')).toBe(FileJson)
    expect(fileIcon('config.yaml')).toBe(Settings)
    expect(fileIcon('config.yml')).toBe(Settings)
    expect(fileIcon('config.toml')).toBe(Settings)
  })

  it('returns the existing fine-grained doc icons', () => {
    expect(fileIcon('README.md')).toBe(FileText)
    expect(fileIcon('CHANGELOG.mdx')).toBe(FileText)
    expect(fileIcon('notes.txt')).toBe(FileText)
    expect(fileIcon('rows.csv')).toBe(FileText)
    expect(fileIcon('out.log')).toBe(FileText)
  })

  it('covers the extended attachment families from the same table', () => {
    expect(fileIcon('headcount.xlsx')).toBe(FileSpreadsheet)
    expect(fileIcon('kickoff.pptx')).toBe(Presentation)
    expect(fileIcon('certificate.pem')).toBe(FileKey)
    expect(fileIcon('installer.dmg')).toBe(Package)
    expect(fileIcon('handbook.epub')).toBe(BookOpen)
  })

  it('returns Paintbrush for stylesheets', () => {
    expect(fileIcon('main.css')).toBe(Paintbrush)
    expect(fileIcon('vars.scss')).toBe(Paintbrush)
    expect(fileIcon('vars.less')).toBe(Paintbrush)
  })

  it('returns Image for image extensions', () => {
    expect(fileIcon('logo.png')).toBe(Image)
    expect(fileIcon('photo.jpg')).toBe(Image)
    expect(fileIcon('photo.jpeg')).toBe(Image)
    expect(fileIcon('anim.gif')).toBe(Image)
    expect(fileIcon('icon.svg')).toBe(Image)
    expect(fileIcon('photo.webp')).toBe(Image)
  })

  it('returns Terminal for shell scripts', () => {
    expect(fileIcon('run.sh')).toBe(Terminal)
    expect(fileIcon('run.bash')).toBe(Terminal)
    expect(fileIcon('run.zsh')).toBe(Terminal)
  })

  it('falls back to generic File for unknown extensions', () => {
    expect(fileIcon('mystery.xyz')).toBe(File)
    expect(fileIcon('binary.bin')).toBe(File)
  })

  it('handles paths with no extension', () => {
    expect(fileIcon('Makefile')).toBe(File)
    expect(fileIcon('LICENSE')).toBe(File)
    expect(fileIcon('')).toBe(File)
  })

  it('is case-insensitive', () => {
    expect(fileIcon('Foo.TS')).toBe(FileCode)
    expect(fileIcon('IMAGE.PNG')).toBe(Image)
  })

  it('handles full paths', () => {
    expect(fileIcon('/abs/path/to/file.ts')).toBe(FileCode)
    expect(fileIcon('relative/path/to/file.css')).toBe(Paintbrush)
  })

  it('falls back to generic File for prototype-chain extensions instead of an inherited value', () => {
    // A bare `iconOverrides[extension] ?? ...` would return Object.prototype's own
    // `constructor` (a function) or `__proto__` (an object), neither of which is a
    // renderable component. The lookup must only honour the table's OWN keys.
    for (const extension of PROTOTYPE_KEY_EXTENSIONS) {
      expect(fileIcon(`evil.${extension}`)).toBe(File)
      expect(fileIcon(`/abs/path/evil.${extension}`)).toBe(File)
      expect(fileIcon(`.${extension}`)).toBe(File)
    }
  })
})
