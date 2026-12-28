// electron-builder afterPack hook (build.afterPack). electron-builder takes one
// hook, so this runs each step in order.

const universalBackendDist = require('./universal-backend-dist.js').default
const macExecutableUuid = require('./mac-executable-uuid.js').default
const payloadFiles = require('./payload-files.js').default

exports.default = async function afterPack(context) {
  await universalBackendDist(context)
  await macExecutableUuid(context)
  await payloadFiles(context)
}
