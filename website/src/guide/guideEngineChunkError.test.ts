import { describe, expect, it } from 'vitest'
import { isGuideEngineChunkError } from './guideEngineLoader'

const failed = (url: string) => new TypeError(`Failed to fetch dynamically imported module: ${url}`)

describe('isGuideEngineChunkError', () => {
  it('names the guide engine chunks, so main.tsx skips its reload', () => {
    expect(isGuideEngineChunkError(failed('http://127.0.0.1:8080/assets/guideActions-Ab12_cD3.js'))).toBe(true)
    expect(isGuideEngineChunkError(failed('http://127.0.0.1:8080/assets/guideEngine-x9Y8.js'))).toBe(true)
  })

  it('leaves every other chunk, and an error with no URL, on the reload path', () => {
    expect(isGuideEngineChunkError(failed('http://127.0.0.1:8080/assets/SettingsPage-Ab12_cD3.js'))).toBe(false)
    expect(isGuideEngineChunkError(failed('http://127.0.0.1:8080/assets/GuideLayer-Ab12_cD3.js'))).toBe(false)
    expect(isGuideEngineChunkError(new TypeError('Importing a module script failed.'))).toBe(false)
    expect(isGuideEngineChunkError(undefined)).toBe(false)
  })
})
