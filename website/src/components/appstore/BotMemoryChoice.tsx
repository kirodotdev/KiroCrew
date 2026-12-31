/**
 * The Bot memory an installed app's Crew API `bots:chat` grant gets, as two radio
 * choices: `read` (the default) or `read_write`. The install approval shows it
 * (`TrustAppModal`), and the app's page keeps it changeable (`AppDetailBotGrants`).
 * Each line says plainly what the choice grants; only `read_write` lets the app use
 * bot messaging (`PUT /api/apps/{name}/bot-memory`).
 */
import type { AppBotMemory } from '../../api/client/apps'
import { i18nT } from '../../i18n/t'

/** Whether an app that asks for *crewApi* gets a Bot memory choice: it holds `bots:chat`. */
export function asksBotMemory(crewApi: string[]): boolean {
  return crewApi.includes('bots:chat')
}

export default function BotMemoryChoice({ name, value, onChange, disabled = false, testId }: {
  /** The radio group's name, unique on the page. */
  name: string
  /** `null` while the setting is unknown: no choice is shown as holding. */
  value: AppBotMemory | null
  onChange: (memory: AppBotMemory) => void
  disabled?: boolean
  testId: string
}) {
  const choices: { value: AppBotMemory; label: string }[] = [
    { value: 'read', label: i18nT('components.appstore.botMemoryChoice.read') },
    { value: 'read_write', label: i18nT('components.appstore.botMemoryChoice.read_write') },
  ]
  return (
    <fieldset className="grid gap-1.5" disabled={disabled} data-testid={testId}>
      <legend className="text-[13px] font-semibold text-text mb-1">{i18nT('components.appstore.botMemoryChoice.heading')}</legend>
      {choices.map(choice => (
        <label key={choice.value} className="flex items-start gap-2 text-[13px] text-text cursor-pointer select-none">
          <input
            type="radio"
            name={name}
            value={choice.value}
            aria-label={choice.label}
            className="mt-0.5"
            checked={value === choice.value}
            onChange={() => onChange(choice.value)}
            style={{ accentColor: 'var(--accent)' }}
          />
          <span className="leading-relaxed">{choice.label}</span>
        </label>
      ))}
    </fieldset>
  )
}
