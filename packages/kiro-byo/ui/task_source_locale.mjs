// Group title and description are a bundled pair so an older cached host locale
// cannot restore the previous chat-only meaning after an upgrade.
export const CHAT_DECISION_GROUP_LABELS = Object.freeze({
  "zh-CN": "对话 / 决策",
  "zh-TW": "對話 / 決策",
  "en": "Chat / Decision",
  "ja": "会話 / 判定",
  "ko": "대화 / 결정"
})
export function taskSourceCopy(key,locale){
  if(key==='records.group.chat') return CHAT_DECISION_GROUP_LABELS[locale]||CHAT_DECISION_GROUP_LABELS.en
  return key
}
