/** Every language the dashboard ships, by its catalog's name, and the way a
 *  scene of `capture-53569-desktop-agent.mjs` changes to one. The pseudo-locale
 *  is a development build's alone. */
import { readdirSync } from 'node:fs'

export const LANGS = readdirSync(new URL('../../src/i18n/locales/', import.meta.url)).filter(f => f.endsWith('.json') && f.split('.').length === 2).map(f => f.slice(0, -5)).filter(lang => lang !== 'en-XA')

/** One sentence a person says to someone else, in each of `LANGS`: at most 60
 *  characters. */
export const KEPT_IN = {
  bn: 'কাল রাতে স্যাম আর বাকি তিনজনের সঙ্গে খেলাটা দেখেছ কি',
  de: 'hast du gestern das Spiel mit Sam und den anderen gesehen',
  en: 'did you see the game last night with Sam and the other three',
  es: 'viste el partido anoche con Sam y los otros tres del trabajo',
  fr: 'tu as vu le match hier soir avec Sam et les trois autres',
  hi: 'क्या तुमने कल रात सैम और बाकी तीनों के साथ मैच देखा',
  it: 'hai visto la partita ieri sera con Sam e gli altri tre',
  ja: '昨日の夜サムとほかの三人と一緒に試合を見ましたか',
  ko: '어젯밤에 샘이랑 다른 세 명하고 같이 경기 봤어요',
  pt: 'você viu o jogo ontem à noite com o Sam e os outros três',
  ru: 'ты смотрел вчера вечером матч с Сэмом и остальными тремя',
  tr: 'dün gece Sam ve diğer üç kişiyle birlikte maçı izledin mi',
  uk: 'ти дивився вчора ввечері матч із Семом та іншими трьома',
  'zh-CN': '你昨天晚上跟山姆还有另外三个人一起看那场比赛了吗',
}

/** Changes *page* to *lang*, as a choice made in another tab does: the page's
 *  own storage is cleared at each load, so a reload would come back English.
 *  Returns once the page speaks it. */
export async function speakIn(page, lang) {
  await page.evaluate(to => {
    localStorage.setItem('mc-lang', to)
    window.dispatchEvent(new StorageEvent('storage', { key: 'mc-lang', newValue: to, storageArea: localStorage }))
  }, lang)
  for (let waited = 0; waited < 10_000; waited += 50) {
    if (await page.evaluate(to => document.documentElement.lang === to, lang)) {
      await page.waitForTimeout(150)
      return
    }
    await page.waitForTimeout(50)
  }
  throw new Error(`the page never spoke ${lang}`)
}
