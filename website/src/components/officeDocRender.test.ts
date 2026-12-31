import { describe, it, expect, vi, afterEach } from 'vitest'

// The real viewers are WASM and draw to a canvas jsdom cannot paint, so each
// is a fake that records how the module builds, loads and frees it.
const ooxml = vi.hoisted(() => {
  const state = { loadImpl: async () => {} }
  const made: { kind: string; opts: Record<string, unknown>; load: ReturnType<typeof vi.fn>; destroy: ReturnType<typeof vi.fn> }[] = []
  const fake = (kind: string) => class {
    load = vi.fn(() => state.loadImpl())
    destroy = vi.fn()
    setScale = vi.fn()
    fitWidth = vi.fn()
    getScale = () => 0.5
    constructor(_host: HTMLElement, opts: Record<string, unknown>) {
      made.push({ kind, opts, load: this.load, destroy: this.destroy })
    }
  }
  return {
    state,
    made,
    fontFiles: vi.fn((opts: unknown) => ({ source: opts })),
    Xlsx: fake('xlsx'),
    Docx: fake('docx'),
  }
})

vi.mock('@silurus/ooxml/xlsx', () => ({ XlsxViewer: ooxml.Xlsx, fontFiles: ooxml.fontFiles, officeFontSubstitutions: [] }))
vi.mock('@silurus/ooxml/docx', () => ({ DocxScrollViewer: ooxml.Docx, fontFiles: ooxml.fontFiles, officeFontSubstitutions: [] }))

import { mountOfficeDoc } from './officeDocRender'

describe('mountOfficeDoc', () => {
  afterEach(() => { ooxml.made.length = 0; ooxml.fontFiles.mockClear(); ooxml.state.loadImpl = async () => {} })

  it('loads a workbook in the sheet viewer with links off and the bundled fonts', async () => {
    const onScale = vi.fn()
    const viewer = await mountOfficeDoc(document.createElement('div'), new ArrayBuffer(4), 'xlsx', new AbortController().signal, onScale)
    expect(ooxml.made.map(m => m.kind)).toEqual(['xlsx'])
    const { opts, load } = ooxml.made[0]
    expect(opts.enableHyperlinks).toBe(false)
    expect(opts.onScaleChange).toBe(onScale)
    expect(load).toHaveBeenCalledOnce()
    const faces = (ooxml.fontFiles.mock.calls[0][0] as { faces: { family: string }[] }).faces
    expect(new Set(faces.map(f => f.family))).toEqual(new Set(['Carlito', 'Caladea']))
    expect(viewer.getScale()).toBe(0.5)
  })

  it('loads a document in the scroll viewer', async () => {
    await mountOfficeDoc(document.createElement('div'), new ArrayBuffer(4), 'docx', new AbortController().signal)
    expect(ooxml.made.map(m => m.kind)).toEqual(['docx'])
    expect(ooxml.made[0].opts.enableHyperlinks).toBe(false)
  })

  it('frees the viewer and throws when the load fails', async () => {
    ooxml.state.loadImpl = async () => { throw new Error('not a document') }
    await expect(mountOfficeDoc(document.createElement('div'), new ArrayBuffer(4), 'docx', new AbortController().signal)).rejects.toThrow('not a document')
    expect(ooxml.made[0].destroy).toHaveBeenCalledOnce()
  })

  it('frees the viewer when the signal aborts during the load', async () => {
    const ctrl = new AbortController()
    ooxml.state.loadImpl = async () => { ctrl.abort() }
    await expect(mountOfficeDoc(document.createElement('div'), new ArrayBuffer(4), 'xlsx', ctrl.signal)).rejects.toThrow()
    expect(ooxml.made[0].destroy).toHaveBeenCalledOnce()
  })
})
