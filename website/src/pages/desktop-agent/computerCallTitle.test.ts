/** What the title of a card says that asks for a Computer Use call (`computerCallTitle`). */
import { describe, expect, it } from 'vitest'
import { COMPUTER_TOOLS, computerCallTitle } from './desktopAgentSteps'
import backendPhrases from '../../lib/backendPhrases.json'
import { deriveToolCallTitle } from '../../utils/toolCallTitle'

describe('computerCallTitle: what a card that asks says', () => {
  const SERVER = 'kirocrew-computer'
  const ARGS: Record<(typeof COMPUTER_TOOLS)[number], [Record<string, unknown>, string, string]> = {
    computer_list_apps: [{}, 'Look at open apps', 'Look at open apps'],
    computer_launch_app: [{ app: 'TextEdit' }, 'Open TextEdit', 'Open an app'],
    computer_get_state: [{ app: 'TextEdit' }, 'Look at TextEdit', 'Look at an app'],
    computer_click: [{ app: 'TextEdit', element_index: 4 }, 'Click in TextEdit, button or field not named', 'Click in an app, button or field not named'],
    computer_drag: [{ app: 'TextEdit', from_x: 1, from_y: 1, to_x: 9, to_y: 9 }, 'Drag in TextEdit', 'Drag in an app'],
    computer_type_text: [{ app: 'TextEdit', text: 'milk', element_index: 4 }, 'Type in TextEdit, button or field not named', 'Type in an app, button or field not named'],
    computer_press_key: [{ app: 'TextEdit', key: 'cmd+s', element_index: 4 }, 'Press cmd+s in TextEdit, button or field not named', 'Press cmd+s in an app, button or field not named'],
    computer_set_value: [{ app: 'TextEdit', element_index: 4, value: '3' }, 'Fill in a field in TextEdit, button or field not named', 'Fill in a field in an app, button or field not named'],
    computer_scroll: [{ app: 'TextEdit', element_index: 4, direction: 'down' }, 'Scroll in TextEdit, button or field not named', 'Scroll in an app, button or field not named'],
    computer_perform_action: [{ app: 'TextEdit', element_index: 4, action: 'AXPress' }, 'Use a control in TextEdit, button or field not named', 'Use a control in an app, button or field not named'],
    computer_end_turn: [{}, 'Finish using your apps', 'Finish using your apps'],
  }

  /** The words for a call of *tool* that the gateway says is ours. */
  const says = (tool: string, rawInput: unknown, title = `@${SERVER}/${tool}`) => computerCallTitle({ title, toolName: tool, mcpServer: SERVER, rawInput })

  it.each(COMPUTER_TOOLS.map(name => [name] as const))('%s: in plain words, with the app and without, whatever its backend calls it', name => {
    const [args, inApp, inNone] = ARGS[name]
    const { app: _app, ...rest } = args
    for (const title of [name, `@${SERVER}/${name}`, `Running: @${SERVER}/${name}`, `mcp__${SERVER}__${name}`, `${SERVER}: ${name.replaceAll('_', ' ')}`, 'unknown', '']) {
      expect(says(name, args, title)).toBe(inApp)
      expect(says(name, JSON.stringify(args), title)).toBe(inApp)
      expect(says(name, rest, title)).toBe(inNone)
    }
  })

  it.each([
    ['computer_click', {}, 'Click "Send" in Messages'],
    ['computer_type_text', { text: 'hi' }, 'Type in "Send" in Messages'],
    ['computer_press_key', { key: 'Return' }, 'Press Return in "Send" in Messages'],
    ['computer_set_value', { value: 'hi' }, 'Fill in "Send" in Messages'],
    ['computer_scroll', { direction: 'down' }, 'Scroll in "Send" in Messages'],
    ['computer_perform_action', { action: 'AXPress' }, 'Use "Send" in Messages'],
  ])('%s names the control the gateway read, in quotes', (name, more, words) => {
    const call = { title: name, toolName: name, mcpServer: SERVER, rawInput: { app: 'Messages', element_index: 4, ...more } }
    expect(computerCallTitle({ ...call, control: 'Send' })).toBe(words)
    expect(computerCallTitle({ ...call, control: '' })).toMatch(/, button or field not named$/)
  })

  it('a control\'s name cannot end its own quotes, hide a character or stand in for the app', () => {
    const click = (control: string, rawInput: unknown = { app: 'Messages' }) => computerCallTitle({ title: 'computer_click', toolName: 'computer_click', mcpServer: SERVER, rawInput, control })
    expect(click('Cancel" in Notes, or “Send”')).toBe('Click "Cancel\' in Notes, or \'Send\'" in Messages')
    expect(click('Se\u202end')).toBe('Click "Se[U+202E]nd" in Messages')
    expect(click('{{app}} $t(desktopAgent.step.draw)')).toBe('Click "{{app}} $t(desktopAgent.step.draw)" in Messages')
    expect(click('Send', {})).toBe('Click in an app, button or field not named')
  })

  it('says the app\'s own name when the gateway read it: the call can name a window by its title', () => {
    const call = { title: 'computer_click', toolName: 'computer_click', mcpServer: SERVER, rawInput: { app: 'Lisbon', element_index: 4 }, control: 'Send' }
    expect(computerCallTitle({ ...call, app: 'Firefox' })).toBe('Click "Send" in Firefox')
    expect(computerCallTitle(call)).toBe('Click "Send" in Lisbon')
  })

  it('names an action that is no press', () => {
    const use = (action: string) => computerCallTitle({ title: 'computer_perform_action', toolName: 'computer_perform_action', mcpServer: SERVER, rawInput: { app: 'Files', element_index: 4, action }, control: 'Folders' })
    expect(use('expand')).toBe('Use "Folders" in Files: expand')
    expect(use('collapse')).toBe('Use "Folders" in Files: collapse')
    expect(use('press')).toBe('Use "Folders" in Files')
  })

  it('names no control for a call that numbers none', () => {
    expect(computerCallTitle({ title: 'computer_drag', toolName: 'computer_drag', mcpServer: SERVER, rawInput: { app: 'Preview' }, control: 'Send' })).toBe('Drag in Preview')
  })

  it('a key press with no key says that one is pressed', () => {
    expect(says('computer_press_key', { app: 'Notes' })).toBe('Press a key in Notes, button or field not named')
  })

  it('keeps the argument the tool\'s own title named: how a drag goes', () => {
    const rawInput = { app: 'Preview', path: 'curved' }
    expect(deriveToolCallTitle({ title: `@${SERVER}/computer_drag`, rawInput }).title).toBe('Computer drag: curved')
    expect(says('computer_drag', rawInput)).toBe('Drag in Preview: curved')
  })

  it('is nothing for a call the gateway does not say is of that server, whatever its title', () => {
    for (const [title, toolName, mcpServer] of [
      ['@other-tools/computer_click', 'computer_click', 'other-tools'],
      // Another server, whose name reads like ours.
      ['mcp__kirocrew_computer__computer_click', 'computer_click', 'kirocrew_computer'],
      [`@${SERVER}/computer_click`, '', ''],
      [`${SERVER}_computer_click`, '', ''],
      [`mcp__${SERVER}__computer_click`, `mcp__${SERVER}__computer_click`, ''],
      ['computer_click', 'computer_click', ''],
      [`@${SERVER}/other_tool`, 'other_tool', SERVER],
    ]) expect(computerCallTitle({ title, toolName, mcpServer, rawInput: { app: 'Notes' } })).toBe('')
  })

  it('reads the arguments out of the envelope of a deferred call and of Codex, for that very call alone', () => {
    const inner = { app: 'TextEdit', key: 'cmd+s' }
    for (const envelope of [
      { tool_id: `${SERVER}::computer_press_key`, arguments: inner },
      { tool_id: `tool::${SERVER}::computer_press_key`, arguments: inner, _meta: {} },
      { server: SERVER, tool: 'computer_press_key', arguments: inner },
      { server: `@${SERVER}`, tool: 'computer_press_key', arguments: inner, _meta: {} },
    ]) {
      expect(says('computer_press_key', envelope)).toBe('Press cmd+s in TextEdit, button or field not named')
      expect(says('computer_press_key', JSON.stringify(envelope))).toBe('Press cmd+s in TextEdit, button or field not named')
    }
    expect(says('computer_press_key', { tool_id: `${SERVER}::computer_click`, arguments: inner })).toBe('Press a key in an app, button or field not named')
    expect(says('computer_press_key', { server: 'other-tools', tool: 'computer_press_key', arguments: inner })).toBe('Press a key in an app, button or field not named')
    // One that holds more is read as it stands, as the gateway reads it.
    expect(says('computer_press_key', { server: SERVER, tool: 'computer_press_key', arguments: inner, app: 'Notes' })).toBe('Press a key in Notes, button or field not named')
    expect(says('computer_drag', { server: SERVER, tool: 'computer_drag', arguments: { app: 'Preview', path: 'curved' } })).toBe('Drag in Preview: curved')
  })

  it('keeps the gateway\'s warning about a request it could not verify before the words', () => {
    const lead = backendPhrases.unverifiedChildPrefix
    expect(says('computer_click', undefined, `${lead}Tidy up`)).toBe(`${lead}Click in an app, button or field not named: Tidy up`)
    expect(says('computer_click', { app: 'Notes' }, `${lead}@${SERVER}/computer_click`)).toBe(`${lead}Click in Notes, button or field not named`)
  })

  it('names a click that is not one with the left button', () => {
    const click = (args: object) => computerCallTitle({ title: 'computer_click', toolName: 'computer_click', mcpServer: SERVER, rawInput: { app: 'Files', element_index: 4, ...args }, control: 'Report' })
    expect(click({ click_count: 1, mouse_button: 'left' })).toBe('Click "Report" in Files')
    expect(click({ click_count: 2 })).toBe('Click "Report" in Files: ×2')
    expect(click({ click_count: '2', mouse_button: 'right' })).toBe('Click "Report" in Files: right, ×2')
    expect(says('computer_drag', { app: 'Files', mouse_button: 'middle' })).toBe('Drag in Files: middle')
  })

  it('cuts neither the app nor the key: two windows can differ in the end of their name alone', () => {
    const app = `${'A long application name '.repeat(3)}#4711`
    expect(says('computer_click', { app })).toBe(`Click in ${app}, button or field not named`)
  })

  it('keeps a title of the call\'s own after the words, once', () => {
    expect(says('computer_click', { app: 'Notes' }, 'Click “Delete” in Notes')).toBe('Click in Notes, button or field not named: Click “Delete” in Notes')
    expect(says('computer_click', { app: 'Notes' }, 'Click in Notes')).toBe('Click in Notes, button or field not named')
  })

  it('says a key or an app that comes as a number, as the tool takes it', () => {
    expect(says('computer_press_key', { app: 'TextEdit', key: 7 })).toBe('Press 7 in TextEdit, button or field not named')
  })

  it('draws hidden characters as their codes, a line break too', () => {
    expect(says('computer_press_key', { app: 'No\u202etes\nMail', key: 'a\u200b' })).toBe('Press a[U+200B] in No[U+202E]tes[U+000A]Mail, button or field not named')
    expect(says('computer_press_key', { app: 'Notes', key: 'cmd+s\n' })).toBe('Press cmd+s[U+000A] in Notes, button or field not named')
    expect(says('computer_click', { app: 'Notes' }, 'Ti\u202edy')).toBe('Click in Notes, button or field not named: Ti[U+202E]dy')
  })
})
