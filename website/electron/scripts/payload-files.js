// electron-builder afterPack step, Windows only: write the number of packed files
// into resources/payload-files.txt. The installer's unpacker reports no error
// when the disk fills up, so the installer counts what arrived and compares
// (build/installer-switch.nsh).

const fs = require('fs')
const path = require('path')

exports.default = async function payloadFiles({ appOutDir, electronPlatformName }) {
  if (electronPlatformName !== 'win32') {
    return
  }
  const entries = fs.readdirSync(appOutDir, { recursive: true, withFileTypes: true })
  const files = entries.filter((entry) => entry.isFile()).length
  fs.writeFileSync(path.join(appOutDir, 'resources', 'payload-files.txt'), String(files))
}
