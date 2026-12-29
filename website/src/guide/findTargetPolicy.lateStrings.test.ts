/**
 * `catalogKeysForName` sees strings registered late for the current language
 * (`i18n/enRest.ts`): the English rest lands without a language change or a
 * new store, so STRINGS_ADDED_EVENT is what drops the cached reverse index.
 */
import { describe, expect, it } from 'vitest'

import { i18next, initI18n, STRINGS_ADDED_EVENT } from '../i18n/index'
import { catalogKeysForName } from './findTargetPolicy'

describe('catalogKeysForName and late strings', () => {
  it('finds a key added after an earlier lookup once STRINGS_ADDED_EVENT fires', () => {
    initI18n('en')
    const name = 'Late strings probe label'
    const KEY = 'pages.lateFindProbe.label'
    // An earlier lookup builds and caches the reverse index without the key.
    // (Other keys may match by template; only the probe key matters here.)
    expect(catalogKeysForName(name)).not.toContain(KEY)

    i18next.addResourceBundle('en', 'translation', { pages: { lateFindProbe: { label: name } } }, true, true)
    // Same store, same language: the cached index still misses it.
    expect(catalogKeysForName(name)).not.toContain(KEY)

    i18next.emit(STRINGS_ADDED_EVENT)
    expect(catalogKeysForName(name)).toContain(KEY)
  })
})
