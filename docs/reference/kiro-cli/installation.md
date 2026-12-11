# Installation

Source: https://kiro.dev/docs/getting-started/installation/ (fetched 2026-11-30)

Upstream retired `/docs/cli/installation/`; installation is now one
surface-agnostic page with a CLI tab. Requirements for the CLI: macOS, Windows 11
(PowerShell), or Linux on glibc 2.34+ or the musl variant.

## Install

```bash
brew install kiro-cli                             # macOS (Homebrew cask)
curl -fsSL https://cli.kiro.dev/install | bash    # macOS and Linux
```

```powershell
irm 'https://cli.kiro.dev/install.ps1' | iex      # Windows
```

Windows needs Windows Terminal or PowerShell, not Command Prompt. Run
`kiro-cli` to sign in, then `kiro-cli chat` in a project directory.

## Linux package alternatives

Check glibc with `ldd --version`; below 2.34 use the musl zip.

**Amazon Linux 2023 and 2027 (RPM repository, x86_64 and aarch64):**

```bash
sudo curl --proto '=https' --tlsv1.2 -sSf https://prod.download.cli.kiro.dev/rpm/kiro-cli.repo -o /etc/yum.repos.d/kiro-cli.repo
sudo dnf install kiro-cli
```

On first install `dnf` asks to import the repository's GPG key; its fingerprint
is `9600 944A F4B4 0FA8 1C3F 6EE8 724E 8BC8 D4F7 DD61`. The repository serves
only the latest release. Hold a version with `sudo dnf upgrade --exclude=kiro-cli`
once, or `exclude=kiro-cli` in `/etc/dnf/dnf.conf`.

**Ubuntu (.deb, x86-64 only; use the zip on ARM):**

```bash
wget https://desktop-release.q.us-east-1.amazonaws.com/latest/kiro-cli.deb
sudo dpkg -i kiro-cli.deb
sudo apt-get install -f
```

**Zip (glibc 2.34+):**

```bash
# x86_64
curl --proto '=https' --tlsv1.2 -sSf 'https://desktop-release.q.us-east-1.amazonaws.com/latest/kirocli-x86_64-linux.zip' -o 'kirocli.zip'
# ARM aarch64
curl --proto '=https' --tlsv1.2 -sSf 'https://desktop-release.q.us-east-1.amazonaws.com/latest/kirocli-aarch64-linux.zip' -o 'kirocli.zip'
```

**Zip (musl, glibc below 2.34):**

```bash
# x86_64
curl --proto '=https' --tlsv1.2 -sSf 'https://desktop-release.q.us-east-1.amazonaws.com/latest/kirocli-x86_64-linux-musl.zip' -o 'kirocli.zip'
# ARM aarch64
curl --proto '=https' --tlsv1.2 -sSf 'https://desktop-release.q.us-east-1.amazonaws.com/latest/kirocli-aarch64-linux-musl.zip' -o 'kirocli.zip'
```

Install: `unzip kirocli.zip && ./kirocli/install.sh` (installs to `~/.local/bin`
and adds it to `PATH` in the shell startup file; `--no-modify-path` prints the
line instead). `sudo ./kirocli/install.sh --global` installs to
`/usr/local/bin` for every user and edits no shell files.

## Updating

The CLI auto-updates in the background and installs on exit. It does not when a
package manager installed it or the user cannot write to its directory:

- Homebrew: `brew upgrade --cask kiro-cli`
- Ubuntu .deb: download `kiro-cli.deb` again and `sudo dpkg -i kiro-cli.deb`
- Amazon Linux RPM: `sudo dnf upgrade kiro-cli` (`kiro-cli update` only prints how)
- Zip with `--global`: `sudo kiro-cli update`

Only the latest build is distributed, so there is no published previous CLI
version to pin to; holding a version means disabling auto-update:

```bash
kiro-cli settings "app.disableAutoupdates" "true"
```

Setting `KIRO_NO_AUTO_UPDATE` to any value also disables auto-update.

## Moving from the desktop app

Kiro CLI 3.0.0 replaces the Kiro CLI desktop app on macOS and Linux with a single
`kiro-cli` binary. Autocomplete and inline suggestions, `kiro-cli translate`, the
dashboard and `kiro-cli doctor` are removed; chats, settings and login carry
over. Most installs move with `kiro-cli update` (run it again if
`kiro-cli --version` still shows 2.x); Homebrew uses
`brew upgrade --cask kiro-cli`, the .deb and RPM installs upgrade the package.
The first 3.0.0 chat removes the files and shell integration the desktop app
left behind.

## Proxy configuration

```bash
export HTTP_PROXY=http://proxy.company.com:8080
export HTTPS_PROXY=http://proxy.company.com:8080
export NO_PROXY=localhost,127.0.0.1,.company.com
# With auth: http://username:password@proxy.company.com:8080
```

Browser sign-in bypasses these: it runs through the operating system's network
stack, not the CLI's proxy configuration.

## Uninstalling

```bash
brew uninstall --cask kiro-cli        # macOS (Homebrew)
kiro-cli uninstall                    # install script or zip, macOS, Linux, Windows
sudo rm /usr/local/bin/kiro-cli       # zip with --global
sudo apt-get remove kiro-cli          # Ubuntu
sudo dnf remove kiro-cli              # Amazon Linux RPM
```

`kiro-cli uninstall` removes `~/.local/bin/kiro-cli` and signs out; it keeps
`~/.kiro`.

## Debugging

```bash
kiro-cli diagnostic    # print system information
kiro-cli issue         # report a bug
```

The chat log is `$TMPDIR/kiro-log/kiro-chat.log` on macOS,
`$XDG_RUNTIME_DIR/kiro-log/kiro-chat.log` on Linux and
`%TEMP%\kiro-log\logs\kiro-chat.log` on Windows; `KIRO_CHAT_LOG_FILE` overrides it.
