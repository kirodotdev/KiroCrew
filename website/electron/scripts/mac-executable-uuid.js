// electron-builder afterPack step: give the macOS app's executables their own
// LC_UUIDs.
//
// electron-builder copies Electron's prebuilt executables into the app and only
// renames them, so the main executable and the helpers keep Electron's LC_UUIDs.
// Every other app built on the same Electron release has the same ones (Docker
// Desktop and balenaEtcher, for example). macOS Local Network privacy maps
// traffic to an app by executable UUID, so it can judge Kiro Crew's traffic
// against another app's permission and refuse every LAN connection (#54375).
//
// This step replaces each slice's LC_UUID with one derived from the app id, the
// version, the file's place in the bundle and the original UUID: the same build
// inputs give the same UUIDs, and another app, another version or another slice
// gets different ones. It runs before signing. An arm64 slice arrives with the
// linker's ad-hoc signature, whose page hashes cover the load commands, so the
// hash of each page the rewrite touched is updated in place and the slice stays
// validly signed in the same way. `codesign` is not used: on the main executable
// it would sign the whole bundle, whose framework is not signed yet. The release
// signing in packaging/signing/sign.sh signs the final bytes as before.

const crypto = require('crypto')
const fs = require('fs')
const path = require('path')

const LC_UUID = 0x1b
const LC_CODE_SIGNATURE = 0x1d
const FAT_MAGIC = 0xcafebabe
const FAT_MAGIC_64 = 0xcafebabf
const MH_MAGIC = 0xfeedface
const MH_MAGIC_64 = 0xfeedfacf
const CSMAGIC_EMBEDDED_SIGNATURE = 0xfade0cc0
const CSMAGIC_CODEDIRECTORY = 0xfade0c02
const HASHES = { 1: 'sha1', 2: 'sha256' }

// The [offset, size] of each Mach-O slice in buf: one for a thin file, one per
// arch for a fat (universal) file.
function sliceRanges(buf) {
  const fatMagic = buf.readUInt32BE(0)
  if (fatMagic === FAT_MAGIC || fatMagic === FAT_MAGIC_64) {
    const wide = fatMagic === FAT_MAGIC_64
    const entry = wide ? 32 : 20
    const out = []
    for (let i = 0, n = buf.readUInt32BE(4); i < n; i++) {
      const at = 8 + i * entry
      const offset = wide ? Number(buf.readBigUInt64BE(at + 8)) : buf.readUInt32BE(at + 8)
      const size = wide ? Number(buf.readBigUInt64BE(at + 16)) : buf.readUInt32BE(at + 12)
      out.push([offset, size])
    }
    return out
  }
  return [[0, buf.length]]
}

// Each slice of buf as { base, size, cputype, uuids, signature }: `uuids` holds
// the offsets of the 16 UUID bytes of each LC_UUID, `signature` the offset of
// the embedded code signature or null. Throws on a file that is not a
// little-endian Mach-O.
function readMachO(buf) {
  return sliceRanges(buf).map(([base, size]) => {
    const magic = buf.readUInt32LE(base)
    if (magic !== MH_MAGIC && magic !== MH_MAGIC_64) {
      throw new Error(`not a Mach-O slice at offset ${base} (magic 0x${magic.toString(16)})`)
    }
    const slice = { base, size, cputype: buf.readUInt32LE(base + 4), uuids: [], signature: null }
    const ncmds = buf.readUInt32LE(base + 16)
    let at = base + (magic === MH_MAGIC_64 ? 32 : 28)
    for (let i = 0; i < ncmds; i++) {
      const cmd = buf.readUInt32LE(at)
      const cmdsize = buf.readUInt32LE(at + 4)
      if (cmdsize < 8 || at + cmdsize > base + size) {
        throw new Error(`malformed load command ${i} in the slice at offset ${base}`)
      }
      if (cmd === LC_UUID) {
        slice.uuids.push(at + 8)
      } else if (cmd === LC_CODE_SIGNATURE) {
        slice.signature = base + buf.readUInt32LE(at + 8)
      }
      at += cmdsize
    }
    return slice
  })
}

// Recompute, in every CodeDirectory of the slice's signature, the hash of each
// code page that holds a byte in [from, to).
function rehashPages(buf, slice, from, to) {
  const sig = slice.signature
  if (buf.readUInt32BE(sig) !== CSMAGIC_EMBEDDED_SIGNATURE) {
    throw new Error(`no embedded code signature at offset ${sig}`)
  }
  for (let i = 0, n = buf.readUInt32BE(sig + 8); i < n; i++) {
    const cd = sig + buf.readUInt32BE(sig + 12 + i * 8 + 4)
    if (buf.readUInt32BE(cd) !== CSMAGIC_CODEDIRECTORY) continue
    const hashOffset = buf.readUInt32BE(cd + 16)
    const nCodeSlots = buf.readUInt32BE(cd + 28)
    const codeLimit = buf.readUInt32BE(cd + 32)
    const hashSize = buf.readUInt8(cd + 36)
    const algorithm = HASHES[buf.readUInt8(cd + 37)]
    const pageSize = 2 ** buf.readUInt8(cd + 39)
    if (!algorithm || pageSize === 1) {
      throw new Error(`unsupported CodeDirectory (hash type ${buf.readUInt8(cd + 37)}, page size ${pageSize})`)
    }
    const first = Math.floor((from - slice.base) / pageSize)
    const last = Math.floor((to - 1 - slice.base) / pageSize)
    for (let page = first; page <= last && page < nCodeSlots; page++) {
      const start = slice.base + page * pageSize
      const end = slice.base + Math.min((page + 1) * pageSize, codeLimit)
      const digest = crypto.createHash(algorithm).update(buf.subarray(start, end)).digest()
      digest.copy(buf, cd + hashOffset + page * hashSize, 0, hashSize)
    }
  }
}

function newUuid(seed, cputype, uuid) {
  const hash = crypto.createHash('sha256').update(`${seed}\0${cputype}\0`).update(uuid).digest()
  const out = hash.subarray(0, 16)
  out[6] = (out[6] & 0x0f) | 0x80 // RFC 9562 version 8: a custom, hash-derived UUID
  out[8] = (out[8] & 0x3f) | 0x80 // RFC 9562 variant
  return out
}

// Rewrite every LC_UUID in buf in place and keep each signed slice's page
// hashes true. Returns [{ cputype, from, to }].
function rewriteUuids(buf, seed) {
  const changes = []
  for (const slice of readMachO(buf)) {
    for (const at of slice.uuids) {
      const from = Buffer.from(buf.subarray(at, at + 16))
      const to = newUuid(seed, slice.cputype, from)
      to.copy(buf, at)
      if (slice.signature !== null) rehashPages(buf, slice, at, at + 16)
      changes.push({ cputype: slice.cputype, from, to })
    }
  }
  return changes
}

// The main executable and each helper app's executable, relative to the .app.
function executables(appPath, productFilename) {
  const list = [path.join('Contents', 'MacOS', productFilename)]
  const frameworks = path.join(appPath, 'Contents', 'Frameworks')
  for (const name of fs.existsSync(frameworks) ? fs.readdirSync(frameworks).sort() : []) {
    if (!name.endsWith('.app')) continue
    const dir = path.join('Contents', 'Frameworks', name, 'Contents', 'MacOS')
    for (const exe of fs.readdirSync(path.join(appPath, dir)).sort()) {
      list.push(path.join(dir, exe))
    }
  }
  return list
}

exports.rewriteUuids = rewriteUuids
exports.readMachO = readMachO

exports.default = async function macExecutableUuid(context) {
  const { appOutDir, electronPlatformName, packager } = context
  // The universal temp packs are merged into the final app, which gets this
  // step on its own afterPack call.
  if (electronPlatformName !== 'darwin' || appOutDir.endsWith('-temp')) {
    return
  }
  const { id, version, productFilename } = packager.appInfo
  const appPath = path.join(appOutDir, `${productFilename}.app`)
  for (const rel of executables(appPath, productFilename)) {
    const file = path.join(appPath, rel)
    const buf = fs.readFileSync(file)
    let changes
    try {
      changes = rewriteUuids(buf, `${id}\0${version}\0${rel.split(path.sep).join('/')}`)
    } catch (err) {
      throw new Error(`${rel}: ${err.message}`, { cause: err })
    }
    if (changes.length === 0) {
      throw new Error(`${rel} has no LC_UUID to make unique`)
    }
    fs.writeFileSync(file, buf)
  }
}
