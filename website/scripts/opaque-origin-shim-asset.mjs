// Emit the opaque-origin shim (src/lib/opaqueOriginShim.ts) as its own small
// classic script, `vendor/opaque-origin-shim.js`, instead of bundling it into the
// dashboard's first load.
//
// Only a remote crew's pane opened through the hub's relay (RFC
// rfc-remote-crew-pane-relay) runs in an opaque origin, and the relay injects this
// script as the FIRST script of that pane's shell
// (instance_pane_shell_rewrite.py), so it runs before any module touches storage.
// A dashboard opened any other way never loads it, so the first load does not grow
// for anyone. `/vendor/` is the existing static mount the relay already serves.
import { readFileSync } from 'node:fs'
import { transformWithEsbuild } from 'vite'

export const OPAQUE_ORIGIN_SHIM_ASSET = 'vendor/opaque-origin-shim.js'

/** The Vite plugin; `source` is the absolute path of the shim's TS module. */
export function opaqueOriginShimAssetPlugin(source) {
  return {
    name: 'kirocrew-opaque-origin-shim-asset',
    apply: 'build',
    async generateBundle() {
      // The module imports nothing, so a plain transform (no bundling) is the
      // whole build: strip the types, wrap it so its names stay private, minify.
      const out = await transformWithEsbuild(readFileSync(source, 'utf-8'), source, {
        loader: 'ts',
        format: 'iife',
        minify: true,
        target: 'es2020',
      })
      this.emitFile({ type: 'asset', fileName: OPAQUE_ORIGIN_SHIM_ASSET, source: out.code })
    },
  }
}
