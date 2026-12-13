// The Linux desktop update's offline trust root. electron-updater checks a
// Linux download only against the sha512 the feed itself carries, and a .deb or
// .rpm then installs as root, so whoever can write the feed can ship code. The
// release lane (publish-linux.yml, packaging/signing/desktop-linux-manifest.py)
// signs a small manifest for every Linux artifact with the release signing key
// the CLI installer and the gateway's wheel engine already pin, and embeds it in
// the feed. Before a Linux download is staged for install, the feed lane asks
// this module whether the bytes on disk match a manifest that key signed.
//
// No manifest is a refusal, not a pass: the publisher that signs and this
// check ship in the same release, so every feed a verifying build can read was
// written by a signing publisher, and a pass-on-missing rule would let a feed
// writer simply drop the field. Builds from before this check ignore the field.

const crypto = require("node:crypto");
const fs = require("node:fs");

const SCHEMA = "kirocrew-desktop-linux-update-v1";
const ALGORITHM = "RSASSA_PKCS1_V1_5_SHA_256";
const FEED_FIELD = "kirocrewSignedManifest";

// packaging/signing/cli-manifest-public.pem, byte for byte. The app ships
// without the packaging tree, so the key is embedded; linux-manifest.test.js
// fails when the two drift.
const PINNED_PUBLIC_KEY_PEM = `-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAt2tt6vwdVxgKVm4FAWdx
pf6ErLwcicPyGPhvIwWE4j6h5b9p31bjKLiiDjLo+uiABO/moR7IQKhiCRiv4wGS
Mfbwvfsa//16UAnCTFDCoZHwB0Vowq4XZ6u4pku1j6PeEpL65jEvor7ukoGKlb9S
BPokMZ7EmbZVnbbIbAUv+gCVj4BX4ijnFZBD2cOrkdAgFGu+iOcDueD3jLLbquaS
t+KKYymCeqj+Ok6t8PLCeQff+YW8a/pEM7Zmm12tcpQtAt8uBIWddOji3uspaVP7
FIRXs6rHj20L7ttOd0jf+4VCFmWOEXN+5g4a/+6G+syqx98VTvEQyp6UufgoAhBC
/1U4nWj7f1TEBExupREqT+YfRjzhRTGcF7G3EJw2fcQMmhIHtZUjs7zwUcsfnXC3
FC2AGzAfq1HetXu9jaNAfRv7Kev1OhoVc3aIN4GwRJYD3O5ARBNRDjPQQVPpZUnk
0uYWidLRT5QQVLbyR/2E++jMarEpdUtddf5jypenilXTAgMBAAE=
-----END PUBLIC KEY-----
`;

// The signer's own caps (cli-manifest.py): a 16 KiB payload, a 1 KiB signature.
const MAX_PAYLOAD_BYTES = 16 * 1024;
const MAX_SIGNATURE_BYTES = 1024;
const BASE64_RE = /^[A-Za-z0-9+/]+={0,2}$/;

function keyId(publicKeyPem) {
  const der = crypto.createPublicKey(publicKeyPem).export({ type: "spki", format: "der" });
  return `sha256:${crypto.createHash("sha256").update(der).digest("hex")}`;
}

function decodeBase64(value, maxBytes) {
  if (typeof value !== "string" || !BASE64_RE.test(value) || value.length > Math.ceil(maxBytes / 3) * 4) {
    return null;
  }
  const bytes = Buffer.from(value, "base64");
  return bytes.length > 0 && bytes.length <= maxBytes ? bytes : null;
}

/** sha512 (base64, the feed's encoding) and size of one open read of `file`. */
async function digestFile(file) {
  const handle = await fs.promises.open(file, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0));
  try {
    const stat = await handle.stat();
    if (!stat.isFile()) throw new Error("the downloaded update is not a regular file");
    const hash = crypto.createHash("sha512");
    let size = 0;
    for await (const chunk of handle.createReadStream({ autoClose: false })) {
      hash.update(chunk);
      size += chunk.length;
    }
    return { sha512: hash.digest("base64"), size };
  } finally {
    await handle.close();
  }
}

/**
 * Whether a downloaded Linux update may be installed.
 *
 * @param {object} args
 * @param {object} args.info      electron-updater's update-downloaded event: the
 *                                parsed feed plus `downloadedFile`
 * @param {string} args.arch      process.arch of this install ("x64" | "arm64")
 * @param {string} args.format    "appimage" | "deb" | "rpm"
 * @param {string} [args.channel] the channel whose feed offered the update
 * @param {string} [args.publicKeyPem] the trusted key; the pinned one by default
 * @returns {Promise<{ok: true} | {ok: false, reason: string}>}
 */
async function verifyLinuxUpdate({ info, arch, format, channel = "", publicKeyPem = PINNED_PUBLIC_KEY_PEM }) {
  const refuse = (reason) => ({ ok: false, reason });
  const signed = info && info[FEED_FIELD];
  if (!signed || typeof signed !== "object") return refuse("the update feed carries no signed manifest");
  const payload = decodeBase64(signed.payload, MAX_PAYLOAD_BYTES);
  const signature = decodeBase64(signed.signature, MAX_SIGNATURE_BYTES);
  if (!payload || !signature) return refuse("the signed manifest is malformed");

  let valid = false;
  try {
    valid = crypto.verify(
      "sha256",
      payload,
      { key: publicKeyPem, padding: crypto.constants.RSA_PKCS1_PADDING },
      signature,
    );
  } catch {
    valid = false;
  }
  if (!valid) return refuse("the manifest signature does not verify against the pinned release key");

  let manifest;
  try {
    manifest = JSON.parse(payload.toString("utf8"));
  } catch {
    return refuse("the signed manifest is not JSON");
  }
  if (!manifest || typeof manifest !== "object") return refuse("the signed manifest is not an object");
  if (manifest.schema !== SCHEMA || manifest.algorithm !== ALGORITHM) {
    return refuse("the signed manifest has an unknown schema");
  }
  if (manifest.key_id !== keyId(publicKeyPem)) return refuse("the signed manifest names another key");
  if (manifest.version !== (info && info.version)) return refuse("the signed manifest is for another version");
  if (manifest.arch !== arch || manifest.format !== format) {
    return refuse("the signed manifest is for another architecture or package format");
  }
  // The published name carries the edition (publish-linux.yml's PUBLISHED_STEM),
  // so an LTS install never takes the oss build or the other way round.
  const stem = channel === "lts" ? "KiroCrew-LTS" : "KiroCrew"; // brand-ok
  const linuxArch = { x64: "x86_64", arm64: "aarch64" }[arch];
  const ext = format === "appimage" ? "AppImage" : format;
  if (manifest.file_name !== `${stem}-${linuxArch}.${ext}`) {
    return refuse("the signed manifest is for another edition");
  }
  if (typeof manifest.sha512 !== "string" || !Number.isSafeInteger(manifest.size)) {
    return refuse("the signed manifest has no digest");
  }

  const file = info && info.downloadedFile;
  if (typeof file !== "string" || !file) return refuse("no downloaded file to check");
  let actual;
  try {
    actual = await digestFile(file);
  } catch (err) {
    return refuse(`the downloaded file could not be read (${(err && err.code) || "error"})`);
  }
  if (actual.size !== manifest.size || actual.sha512 !== manifest.sha512) {
    return refuse("the downloaded file does not match the signed manifest");
  }
  return { ok: true };
}

module.exports = {
  verifyLinuxUpdate,
  FEED_FIELD,
  SCHEMA,
  ALGORITHM,
  PINNED_PUBLIC_KEY_PEM,
};
