import { afterEach, describe, expect, it } from 'vitest'

import { i18next } from '../../i18n/all'
import { localizedServerCopy } from './serverCopy'

// The server's messages as `acp/harness/antigravity.py` and `agent_sdk/host_auth.py`
// build them on a Linux x86_64 gateway host.
const INSTALL =
  'Download https://dl.google.com/agy-extensions/releases/linux/agy-acp-server-1.5.2-linux-x86_64.zip and unpack '
  + 'agy_acp_server.par and localharness_external into one directory on PATH, or set ANTIGRAVITY_ACP_BIN to its '
  + 'agy_acp_server executable. Kiro Crew verifies Google Antigravity ACP 1.4.4 and 1.5.2 only and refuses other '
  + 'versions until they are verified.'
// The install help on a host Google publishes no archive for.
const INSTALL_ANY_HOST =
  'Kiro Crew verifies Google Antigravity ACP 1.4.4 and 1.5.2 only and refuses other versions until they are '
  + 'verified. Install 1.5.2: download agy-acp-server-1.5.2-PLATFORM.zip from '
  + 'https://dl.google.com/agy-extensions/releases/OS/ (OS is macos, linux or windows; PLATFORM is darwin-arm64, '
  + 'darwin-x86_64, linux-x86_64, linux-arm64, windows-x86_64 or windows-arm64), or set ANTIGRAVITY_ACP_BIN to its '
  + 'agy_acp_server executable.'
const SIGN_IN =
  'Google Antigravity ACP signs in on its own. In a terminal on the gateway host, set auth.type to oauth-personal '
  + 'in $GEMINI_HOME/antigravity-acp/settings.json and start a new chat; the runtime opens Google sign-in in the '
  + "browser. After setup, the gateway owner can open such a terminal from the dashboard's Terminal panel, where "
  + 'that panel is on. Kiro Crew verifies Google Antigravity ACP 1.4.4 and 1.5.2 only and refuses other '
  + 'versions.'

describe('localizedServerCopy', () => {
  afterEach(async () => { await i18next.changeLanguage('en') })

  it('returns the English the server sent in English', () => {
    expect(localizedServerCopy(INSTALL)).toBe(INSTALL)
    expect(localizedServerCopy(INSTALL_ANY_HOST)).toBe(INSTALL_ANY_HOST)
    expect(localizedServerCopy(SIGN_IN)).toBe(SIGN_IN)
  })

  it('translates the install steps and keeps the URL, file names and versions as sent', async () => {
    await i18next.changeLanguage('de')
    expect(localizedServerCopy(INSTALL)).toBe(
      'Lade https://dl.google.com/agy-extensions/releases/linux/agy-acp-server-1.5.2-linux-x86_64.zip herunter und '
      + 'entpacke agy_acp_server.par und localharness_external in ein gemeinsames Verzeichnis im PATH, oder setze '
      + 'ANTIGRAVITY_ACP_BIN auf die ausführbare Datei agy_acp_server. Kiro Crew verifiziert nur Google Antigravity '
      + 'ACP 1.4.4 und 1.5.2 und lehnt andere Versionen ab, bis sie verifiziert sind.',
    )
  })

  it('translates the sign-in help and joins its sentences the way Chinese does', async () => {
    await i18next.changeLanguage('zh-CN')
    expect(localizedServerCopy(SIGN_IN)).toBe(
      'Google Antigravity ACP 需要自行登录。在网关主机的终端中，将 $GEMINI_HOME/antigravity-acp/settings.json 中的 '
      + 'auth.type 设为 oauth-personal，然后开始新聊天；运行时会在浏览器中打开 Google 登录。设置完成后，网关所有者可以在'
      + '仪表板的“终端”面板中打开这样的终端（前提是该面板已开启）。Kiro Crew 仅验证了 Google Antigravity ACP '
      + '1.4.4和1.5.2，会拒绝其他版本。',
    )
  })

  it('keeps the verified list and the version to install apart on any host', async () => {
    await i18next.changeLanguage('de')
    const out = localizedServerCopy(INSTALL_ANY_HOST)
    expect(out).toContain('verifiziert nur Google Antigravity ACP 1.4.4 und 1.5.2 und')
    expect(out).toContain('Installiere 1.5.2: Lade agy-acp-server-1.5.2-PLATFORM.zip')
  })

  it('keeps the product name the server sent, whatever this dashboard is called', async () => {
    await i18next.changeLanguage('de')
    const renamed = INSTALL.replace('Kiro Crew', 'Acme Crew')
    expect(localizedServerCopy(renamed)).toContain('ausführbare Datei agy_acp_server. Acme Crew verifiziert nur')
  })

  it('renders a message the catalog does not know, or a reworded one, as sent', async () => {
    await i18next.changeLanguage('de')
    const other = 'Codex is a separate tool that signs in on its own.'
    expect(localizedServerCopy(other)).toBe(other)
    const reworded = INSTALL.replace('one directory on PATH', 'a directory on PATH')
    expect(localizedServerCopy(reworded)).toBe(reworded)
    // The version to install appears twice; two different versions are not this message.
    const mismatched = INSTALL_ANY_HOST.replace('agy-acp-server-1.5.2', 'agy-acp-server-1.6.0')
    expect(localizedServerCopy(mismatched)).toBe(mismatched)
  })
})
