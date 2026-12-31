// electron-builder afterPack step, rpm only: keep what the post-install made when the
// rpm is updated.
//
// The post-install links /usr/bin/kirocrew-desktop and installs the AppArmor profile, and
// electron-builder's removal script takes both away without asking whether the package goes
// for good. In an update rpm runs that script of the OLD package after the new package's
// post-install, so the new version ends without its command.
//
// Two of fpm's options prevent that:
//   --after-upgrade     what the post-install does in an update. Given it, fpm lets this
//                       package's removal script run at an uninstall alone.
//   --rpm-posttrans     runs last, after the old package's removal script. An installed
//                       package that removes too much cannot be changed any more, so this
//                       does the post-install again. Only when the command is gone: the
//                       old script takes both or neither, and a second post-install takes
//                       seconds.
// The text is electron-builder's own post-install, with the names of the channel that is
// being built.

const fs = require('fs')

exports.default = async function rpmUpdateScripts({ electronPlatformName, packager, targets }) {
  const rpm = electronPlatformName === 'linux' && targets.find((target) => target.name === 'rpm')
  if (!rpm) {
    return
  }
  const { afterInstall } = await rpm.scriptFiles
  const posttrans = `${afterInstall}.posttrans`
  const unlessThere = `[ -x '/usr/bin/${packager.executableName}' ] && exit 0\n`
  fs.writeFileSync(posttrans, unlessThere + fs.readFileSync(afterInstall, 'utf8'))
  rpm.options.fpm = [
    ...(rpm.options.fpm ?? []),
    '--after-upgrade', afterInstall,
    '--rpm-posttrans', posttrans,
  ]
}
