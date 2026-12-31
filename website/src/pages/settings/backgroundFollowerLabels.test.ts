import { sameAsBackgroundEffortLabels, sameAsBackgroundModelLabels } from './backgroundFollowerLabels'

describe('sameAsBackgroundModelLabels', () => {
  it('names the inherited model on the unset option and leaves model ids alone', () => {
    expect(sameAsBackgroundModelLabels(['auto', 'claude-opus-4.8'], 'claude-haiku-4.5'))
      .toEqual(['Same as Background (claude-haiku-4.5)', 'claude-opus-4.8'])
  })

  it.each([[''], ['auto']])('says Auto while the backend picks the inherited model (%j)', inherited => {
    expect(sameAsBackgroundModelLabels(['auto'], inherited)).toEqual(['Same as Background (Auto)'])
  })

  it('names no model before the inherited one is known', () => {
    expect(sameAsBackgroundModelLabels(['auto'], undefined)).toEqual(['Same as Background'])
  })
})

describe('sameAsBackgroundEffortLabels', () => {
  it('names the inherited effort on the unset level and labels the others', () => {
    expect(sameAsBackgroundEffortLabels(['', 'low'], 'high'))
      .toEqual(['Same as Background (High)', 'Low'])
  })

  it('says Model default while no effort is inherited either', () => {
    expect(sameAsBackgroundEffortLabels([''], '')).toEqual(['Same as Background (Model default)'])
  })

  it('names no effort before the inherited one is known', () => {
    expect(sameAsBackgroundEffortLabels([''], undefined)).toEqual(['Same as Background'])
  })
})
