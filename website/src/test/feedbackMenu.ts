import { fireEvent, screen } from '@testing-library/react'
import { i18nT } from '../i18n/t'

/** Open the nav rail's Feedback menu and return one of its items. */
export async function feedbackMenuItem(key: 'app.suggest_a_feature' | 'app.something_broken'): Promise<HTMLElement> {
  const trigger = await screen.findByRole('button', { name: i18nT('app.send_us_feedback') })
  fireEvent.keyDown(trigger, { key: 'Enter' })
  return screen.findByRole('menuitem', { name: i18nT(key) })
}
