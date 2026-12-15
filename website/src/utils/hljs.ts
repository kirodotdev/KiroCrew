import hljs from 'highlight.js/lib/core'
import { registerHljsLanguages } from './hljsLanguages'

// Main-thread hljs instance. No dashboard module imports it: code blocks
// highlight in a Web Worker (see highlightClient.ts / hljsWorker.ts), so the main
// thread never runs hljs's backtracking-prone matcher regex, and without a worker
// a block stays plain text. Only tests load it, to check the language set.
registerHljsLanguages(hljs)

export default hljs
