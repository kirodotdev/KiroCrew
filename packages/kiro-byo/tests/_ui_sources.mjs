// Shared helper: read the union of all ui/*.mjs sources.
// After the index.mjs modularisation (2026-12-13) the UI is split across
// page modules. Tests that assert on textual content should read the union
// of every ui/*.mjs file so assertions remain valid regardless of which
// module a piece of code lives in.
import {readFileSync,readdirSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
const UI_DIR=new URL('../ui/',import.meta.url)
export function readAllUi(){
  return readdirSync(UI_DIR)
    .filter(n=>n.endsWith('.mjs'))
    .sort()
    .map(n=>readFileSync(new URL(n,UI_DIR),'utf8'))
    .join('')
}
