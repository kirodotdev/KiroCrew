/** Capture: the create-skill form with an accented name typed, over the name it is saved under. */
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { initI18n } from '../src/i18n/all'
import SkillForm, { type SkillFormData } from '../src/components/SkillForm'
import '../src/index.css'

function Scene() {
  const [data, setData] = useState<SkillFormData>({ name: 'Caf\u00e9', category: '', description: '', triggers: '', tags: '', always: false, body: '' })
  return <SkillForm data={data} onChange={setData} />
}

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <div data-capture-root style={{ width: 560, margin: '16px auto', background: 'var(--bg)', padding: 16 }}><Scene /></div>,
)
