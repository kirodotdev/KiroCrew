/**
 * The dashboard's look: bot branding, custom themes (list, create, install,
 * update, delete, detail), and the server-authoritative theme boot and
 * display config.
 */

import type { ClientTransport } from './transport'
import { asFirstScreenRead } from '../readGate'
import type { TranslucentPanelsStored } from '../../utils/liquidGlass'

/** `POST /api/themes/{slug}/refresh`: the install response plus what changed. */
export interface ThemeRefreshResult {
  ok: true
  slug: string
  refresh: {
    type: 'github' | 'local'
    url?: string
    path?: string
    previous_commit: string | null
    commit: string | null
    changed: boolean
  }
}

export function createThemesEndpoints({ post, put, del, j, jfetch: fetch, sessionKeyHeader: _sk }: ClientTransport) {
  const branding = {
    branding: () => fetch('/api/dashboard/branding').then(j) as Promise<{
      bot_name: string
      /** `dashboard.instance_label`; empty when unset. */
      instance_label?: string
      avatar: string
      direct_local?: boolean
      /** Whether the gateway host can open a file manager right now: the launcher
       *  `/api/reveal` starts, and on Linux a desktop session for it. */
      desktop_launcher?: boolean
      /** `dashboard.remote_editor`, each value the schema refuses already read as "". */
      remote_editor?: { editor?: string; host?: string }
    }>,
  }

  const themeList = {
    // Custom Themes
    themes: () => fetch('/api/themes').then(j),
  }

  const themeEditing = {
    createTheme: (body: object) => post('/api/themes', body).then(j),
    installTheme: (source: { type: 'local'; path: string } | { type: 'github'; url: string }) =>
      post('/api/themes/install', { source }).then(j),
    /** Install a pack from a `.zip` the browser picked. The body is the archive
     *  itself, so a browser that is not on the gateway host (a phone, a laptop
     *  through a tunnel) can install without a folder path on the gateway. */
    installThemeZip: (file: Blob) =>
      fetch('/api/themes/install-zip', {
        method: 'POST',
        headers: { 'Content-Type': 'application/zip', ..._sk },
        body: file,
      }).then(j),
    /** Re-install an installed pack from the GitHub repo or folder its install
     *  recorded. The server reads the source from that record; nothing in the
     *  request can name one. */
    refreshTheme: (slug: string) =>
      post('/api/themes/' + encodeURIComponent(slug) + '/refresh', {}).then(j) as Promise<ThemeRefreshResult>,
    updateTheme: (slug: string, body: object) => put('/api/themes/' + encodeURIComponent(slug), body).then(j),
    deleteTheme: (slug: string) => del('/api/themes/' + encodeURIComponent(slug)).then(j),
    themeDetail: (slug: string) => fetch('/api/themes/' + encodeURIComponent(slug)).then(j),
    // Workspace theme config (server-authoritative)
    // A fresh browser asked already, from index.html's head; that answer is taken
    // once. One that failed or was not ok there is asked again here, through the
    // app's own request path.
    themeBoot: () => {
      const w = window as { __mcThemeBoot?: Promise<Response> }
      const early = w.__mcThemeBoot
      // The page's look is part of its first screen.
      const ask = () => asFirstScreenRead(() => fetch('/api/theme/boot'))
      if (!early) return ask().then(j)
      w.__mcThemeBoot = undefined
      return early
        .then(r => (r.ok ? r : ask()), ask)
        .then(j)
    },
    updateThemeConfig: (body: {
      mode?: string
      color?: string
      /** BCP-47 UI language tag; '' means follow the browser. */
      language?: string
      /** The Translucent panels switch; '' means never chosen on this workspace. */
      translucent_panels?: TranslucentPanelsStored
      /** Scheduled mode's switch times, 24-hour `HH:MM`; '' means never saved. */
      schedule_light?: string
      schedule_dark?: string
      onboarded?: boolean
      import_onboarded?: boolean
    }) =>
      put('/api/config/theme', body).then(j),
  }

  return { branding, themeList, themeEditing }
}
