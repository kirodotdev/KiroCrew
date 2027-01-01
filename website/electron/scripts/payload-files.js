// electron-builder afterPack step, Windows only: write into resources/payload-files.txt
// the number of packed files, and below it the ones that thousands of others depend on. The
// installer's unpacker reports no error when the disk fills up, so the installer counts
// what arrived and compares (build/installer-switch.nsh). It lets a file in a thousand be
// missing, but none of the named ones.

const fs = require('fs')
const path = require('path')

// What the packing adds to the tree: the archives, their indexes and what reads them
// (packaging/pack_python_modules.py, packaging/pack_botocore_data.py). Without one of them
// the app does not start, or no AWS service of it answers.
const REQUIRED = [
  '00-kirocrew-packed-modules.pth',
  '_kirocrew_packed.idx',
  '_kirocrew_packed.py',
  '_kirocrew_packed.zip',
  'botocore/_packed_data.py',
  'botocore/data.zip',
  'kiro_crew/_packed_modules.idx',
  'kiro_crew/_packed_modules.zip',
].map((name) => path.join('resources', 'backend-dist', 'kirocrew-backend', 'Lib', 'site-packages', name))

exports.default = async function payloadFiles({ appOutDir, electronPlatformName }) {
  if (electronPlatformName !== 'win32') {
    return
  }
  const entries = fs.readdirSync(appOutDir, { recursive: true, withFileTypes: true })
  const files = entries.filter((entry) => entry.isFile())
  const names = new Set(files.map((entry) => path.relative(appOutDir, path.join(entry.parentPath, entry.name))))
  // One that is lost by now would be missing in the count too, and no install would tell.
  const missing = REQUIRED.filter((name) => !names.has(name))
  if (missing.length) {
    throw new Error(`the packed app lacks ${missing.join(', ')}`)
  }
  const lines = [names.size, ...REQUIRED]
  fs.writeFileSync(path.join(appOutDir, 'resources', 'payload-files.txt'), lines.map((line) => `${line}\n`).join(''))
}
