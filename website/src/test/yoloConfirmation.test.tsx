import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { YoloConfirmationText } from '../components/yoloConfirmation'
import { i18nT } from '../i18n/t'

describe('YoloConfirmationText', () => {
  it.each([
    ['30m', 'pages.settings.securityPanel.yolo_duration_30m'],
    ['1h', 'pages.settings.securityPanel.yolo_duration_1h'],
    ['12h', 'pages.settings.securityPanel.yolo_duration_12h'],
    ['24h', 'pages.settings.securityPanel.yolo_duration_24h'],
    [undefined, 'pages.settings.securityPanel.yolo_duration_6h'],
  ] as const)('names the %s duration in the expiration line', (duration, key) => {
    render(<YoloConfirmationText duration={duration} />)
    const expected = i18nT('components.approvalModePicker.yolo_expiration_timed', { duration: i18nT(key) })
    expect(screen.getByText(expected)).toBeTruthy()
  })

  it('says it lasts until shutdown', () => {
    render(<YoloConfirmationText duration="until_shutdown" />)
    expect(screen.getByText(i18nT('components.approvalModePicker.yolo_expiration_until_shutdown'))).toBeTruthy()
  })
})
