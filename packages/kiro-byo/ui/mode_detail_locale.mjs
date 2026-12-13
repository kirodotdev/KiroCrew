// Keep this small label available even when the running host still serves an
// older locale dictionary. All five translations ship inside the Core UI.
export const MODE_DETAILS_TITLES = Object.freeze({
  'zh-CN': '形态详情',
  'zh-TW': '形態詳情',
  'en': 'Form details',
  'ja': '形態の詳細',
  'ko': '형태 세부 정보',
})

export function modeDetailsTitle(locale, messages = {}) {
  const key = 'mode.details_title'
  const translated = messages?.[key]
  if (typeof translated === 'string' && translated.trim() && translated !== key) return translated
  return MODE_DETAILS_TITLES[locale] || MODE_DETAILS_TITLES.en
}
