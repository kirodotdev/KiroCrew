// No build runs this now: package.json names no beforePack hook, so no pack
// ships the Ask app (docs/build/desktop-app.md). What follows describes it as
// it ran, for the day a person can choose the app.
//
// electron-builder beforePack hook (build.beforePack): build the Ask app for a
// macOS pack and stage it in native/ask-app/build/app.noindex, where
// mac.extraFiles copies it into the app's Contents/Applications. Spotlight
// skips that folder, so a checkout never registers the staged bundle as an
// app of its own. electron-builder runs this at the start of every pack, so a
// build started without packaging/build-desktop.sh ships the Ask app too, and
// never a bundle an earlier build left in that git-ignored folder.
//
// The Ask app takes the values this pack gives the containing app: the id
// electron-builder uses (`packager.appInfo.id`, which `-c.appId` changes), the
// display name and icon of the merged mac config (`-c.mac.*` overrides
// included) and the version with `extraMetadata` applied. A universal build
// packs x64 and arm64 one after the other, each starting with this hook, and
// @electron/universal then merges two apps whose Ask app files must be
// identical, so one process stages once for the same values and both packs
// copy that bundle.

const { spawn } = require('child_process')
const path = require('path')

const HELPER = path.resolve(__dirname, '..', '..', '..', 'packaging', 'desktop-ask-app.sh')

/** The values the Ask app is staged with, read from a beforePack context. */
function askAppInputs({ packager }) {
  const mac = packager.platformSpecificBuildOptions || {}
  const icon = typeof mac.icon === 'string' && mac.icon !== '' ? path.resolve(packager.projectDir, mac.icon) : ''
  const inputs = {
    electronDir: packager.projectDir,
    appId: packager.appInfo.id,
    displayName: (mac.extendInfo || {}).CFBundleDisplayName,
    icon,
    version: packager.appInfo.version,
  }
  for (const [name, value] of Object.entries(inputs)) {
    if (typeof value !== 'string' || value === '') throw new Error(`the Ask app needs this build's ${name}`)
  }
  return inputs
}

/** Run bash with *args*, its output in the build log; rejects on a non-zero exit. */
function runStage(args) {
  return new Promise((resolve, reject) => {
    const child = spawn('bash', args, { stdio: ['ignore', 'inherit', 'inherit'] })
    child.on('error', reject)
    child.on('close', (code, signal) => {
      if (code === 0) resolve()
      else reject(new Error(`staging the Ask app failed (${signal || `exit ${code}`})`))
    })
  })
}

/**
 * A beforePack hook that stages through *run*, which runs bash with the
 * helper and its arguments. It keeps the last values it staged, since the
 * folder holds only that bundle: the same values again reuse it, any other
 * values stage again.
 *
 * @param {(args: string[]) => Promise<void>} [run]
 */
function askAppStager(run = runStage) {
  let last = null
  async function stage({ electronDir, appId, displayName, icon, version }) {
    await run([HELPER, electronDir, appId, displayName, icon, version])
  }
  return async function stageAskApp(context) {
    if (context.electronPlatformName !== 'darwin') return
    const inputs = askAppInputs(context)
    const key = JSON.stringify(inputs)
    if (last === null || last.key !== key) last = { key, staged: stage(inputs) }
    await last.staged
  }
}

exports.askAppInputs = askAppInputs
exports.askAppStager = askAppStager
exports.runStage = runStage
exports.default = askAppStager()
