import { describe, it, expect } from 'vitest'
import { baseRelease, compareVersions } from './releaseVersion'

describe('compareVersions', () => {
  it('orders release cores numerically, not lexically', () => {
    expect(compareVersions('0.10.0', '0.9.0')).toBe(1)
    expect(compareVersions('0.9.0', '0.10.0')).toBe(-1)
    expect(compareVersions('1.0.0', '0.999.0')).toBe(1)
  })

  it('zero-pads the shorter core so 0.6 and 0.6.0 are the same release', () => {
    expect(compareVersions('0.6', '0.6.0')).toBe(0)
    expect(compareVersions('0.6.0.0', '0.6')).toBe(0)
  })

  it('ranks a release above every prerelease of itself', () => {
    expect(compareVersions('0.6.0', '0.6.0-rc.2')).toBe(1)
    expect(compareVersions('0.6.0rc4', '0.6.0')).toBe(-1)
    expect(compareVersions('0.6.0', '0.6.0.dev20260806065257')).toBe(1)
  })

  it('orders a prerelease line numerically past nine', () => {
    // A plain string compare says rc10 < rc9, and the insider line does reach
    // double digits.
    expect(compareVersions('0.2.0rc10', '0.2.0rc9')).toBe(1)
    expect(compareVersions('0.2.0rc8', '0.2.0rc9')).toBe(-1)
    expect(compareVersions('0.6.0-rc.10', '0.6.0-rc.2')).toBe(1)
  })

  it('reads the tag and wheel spellings of one prerelease as equal', () => {
    // `release.yml` maps `v0.6.0-rc.2` to the wheel version `0.6.0rc2`.
    expect(compareVersions('0.6.0-rc.2', '0.6.0rc2')).toBe(0)
  })

  it('ignores a build/local segment, which identifies a build and not a version', () => {
    expect(compareVersions('0.6.0+abc123', '0.6.0')).toBe(0)
    expect(compareVersions('0.6.0-rc.2+abc123', '0.6.0-rc.2')).toBe(0)
  })

  it('orders nightly stamps by their timestamp', () => {
    expect(
      compareVersions('0.6.0-nightly.20260806t065257', '0.6.0-nightly.20260805t065257'),
    ).toBe(1)
  })

  it('answers null when either side carries no numeric core', () => {
    // The caller treats null as "do not show this section": a spelling nobody
    // anticipated must produce NO notes rather than misplaced ones.
    expect(compareVersions('Unreleased', '0.6.0')).toBeNull()
    expect(compareVersions('0.6.0', '—')).toBeNull()
    expect(compareVersions('', '0.6.0')).toBeNull()
  })
})

describe('baseRelease', () => {
  it('drops every prerelease, dev and build spelling the pipeline emits', () => {
    expect(baseRelease('0.8.0')).toBe('0.8.0')
    expect(baseRelease('0.8.0-insider.1')).toBe('0.8.0')
    expect(baseRelease('0.8.0-rc.2')).toBe('0.8.0')
    expect(baseRelease('0.8.0rc4')).toBe('0.8.0')
    expect(baseRelease('0.8.0.dev20260806065257')).toBe('0.8.0')
    expect(baseRelease('0.8.0-nightly.20260806t065257')).toBe('0.8.0')
    expect(baseRelease('0.8.0+abc123')).toBe('0.8.0')
    expect(baseRelease(' 0.10.1 ')).toBe('0.10.1')
  })

  it('folds a fourth numeric segment, a build number within the release', () => {
    expect(baseRelease('0.7.1.5')).toBe('0.7.1')
    expect(baseRelease('0.7.1.5-insider.1')).toBe('0.7.1')
  })

  it('returns null when there is no numeric core', () => {
    expect(baseRelease('Unreleased')).toBeNull()
    expect(baseRelease('')).toBeNull()
  })
})
