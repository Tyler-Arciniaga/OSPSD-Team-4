# Install Focus Day

How to install `focus-day`, the Focus Day terminal app, on Windows, macOS or
Linux. You do not need `git`, Python or any developer tools. When you are
done, go on with [GETTING_STARTED.md](GETTING_STARTED.md) (section 3).

Every release is listed on the
[releases page](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/releases?q=focus-day-v).
What changed in each one is in [CHANGELOG.md](../tui/CHANGELOG.md).

Pick your computer:

- [Windows](#windows)
- [macOS](#macos)
- [Linux](#linux)

Then see [Sign in and first run](#sign-in-and-first-run),
[Upgrade](#upgrade) and [Uninstall](#uninstall).

## Windows

### Easiest: Scoop

[Scoop](https://scoop.sh) is a free installer for Windows programs. Open
**PowerShell** (Start menu, type `PowerShell`) and run, one line at a time:

```powershell
scoop bucket add team4 https://github.com/Tyler-Arciniaga/scoop-bucket
scoop install focus-day
focus-day --version
```

Scoop checks the download against a fingerprint (a hash) for you, so you can
skip [Verify the download](#verify-the-download). If you do not have Scoop,
use the download below.

### Download the program yourself

1. Open the [releases page](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/releases?q=focus-day-v)
   and the newest release.
2. Under **Assets**, download `focus-day-windows-x64.exe` and `SHA256SUMS`
   into your **Downloads** folder.
3. Verify the download (below).
4. In PowerShell, run it:

   ```powershell
   cd $HOME\Downloads
   .\focus-day-windows-x64.exe --version
   ```

**Windows protected your PC.** The first run may show a blue SmartScreen
window, because we do not pay for a code signing certificate. If you checked
the download, choose **More info**, then **Run anyway**. This appears once
per downloaded file.

To run it from anywhere, put it in a folder on your `PATH`, or just use the
full path each time.

### Verify the download

In PowerShell, in the folder with both files:

```powershell
(Get-FileHash .\focus-day-windows-x64.exe -Algorithm SHA256).Hash.ToLower()
Select-String focus-day-windows-x64.exe SHA256SUMS
```

The long string printed by the first command must be the same as the one at
the start of the line the second command prints. If it differs, delete the
file and download it again; do not run it.

### With Python tools (optional)

If you already use [uv](https://docs.astral.sh/uv/): `uv tool install focus-day-tui`.

## macOS

### Easiest: Homebrew

[Homebrew](https://brew.sh) is a free installer for macOS programs. Open
**Terminal** (press Cmd+Space, type `Terminal`) and run:

```sh
brew install tyler-arciniaga/tap/focus-day
focus-day --version
```

Homebrew checks the download against a fingerprint for you, so you can skip
the verification below. Homebrew files are not quarantined, so macOS does not
show the warning below either.

### Download the program yourself

1. Open the [releases page](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/releases?q=focus-day-v)
   and the newest release.
2. Under **Assets**, download `SHA256SUMS` and the program for your Mac:
   `focus-day-macos-arm64` for Apple silicon (M1 or newer), or
   `focus-day-macos-x64` for an Intel Mac. (Apple menu, **About This Mac**
   shows which chip you have.) Both go in your **Downloads** folder.
3. Verify the download (below).
4. In Terminal, make it runnable and run it (use your file's name):

   ```sh
   cd ~/Downloads
   chmod +x focus-day-macos-arm64
   ./focus-day-macos-arm64 --version
   ```

**"focus-day cannot be opened because the developer cannot be verified"**
(Gatekeeper). We do not pay for Apple notarization. If you checked the
download, either:

- remove the quarantine mark and run it again:

  ```sh
  xattr -d com.apple.quarantine ~/Downloads/focus-day-macos-arm64
  ```

- or open **System Settings**, **Privacy & Security**, scroll to the message
  about `focus-day-macos-arm64`, and choose **Open Anyway**.

### Verify the download

In Terminal, in the folder with both files:

```sh
shasum -a 256 -c SHA256SUMS --ignore-missing
```

It must print `OK` for your file. `FAILED` means delete the file and download
it again.

### With Python tools (optional)

If you already use [uv](https://docs.astral.sh/uv/): `uv tool install focus-day-tui`.

## Linux

### Easiest: Homebrew

If you use [Homebrew on Linux](https://docs.brew.sh/Homebrew-on-Linux):

```sh
brew install tyler-arciniaga/tap/focus-day
focus-day --version
```

### Download the program yourself

The program is for 64-bit Intel/AMD Linux (`x86_64`; check with `uname -m`).

1. Download `focus-day-linux-x64` and `SHA256SUMS` from the newest release on
   the [releases page](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/releases?q=focus-day-v).
2. In a terminal, in the folder with both files, verify the download:

   ```sh
   sha256sum -c SHA256SUMS --ignore-missing
   ```

   It must print `focus-day-linux-x64: OK`.
3. Install it for your user and run it:

   ```sh
   install -Dm755 focus-day-linux-x64 ~/.local/bin/focus-day
   focus-day --version
   ```

   If the shell says `command not found`, add `~/.local/bin` to your `PATH`.

Linux shows no warning for downloaded programs.

### With Python tools (optional)

If you already use [uv](https://docs.astral.sh/uv/): `uv tool install focus-day-tui`.
With pipx, you need Python 3.14: `pipx install focus-day-tui`.

## Sign in and first run

Run `focus-day` in a terminal. It connects to the deployed Focus Day service
by itself; you set nothing. The services sleep when idle, so the first
request after a break can take up to a minute.
[GETTING_STARTED.md](GETTING_STARTED.md) takes you through waking the
services, signing in with your group's Google account, connecting your
accounts and your first plan.

On a Linux computer with no keychain, start it with
`focus-day --store-token-in-file`.

## Optional: check where the file came from

The checksum shows the file arrived intact. To also prove that GitHub built
it from this repository's release workflow, use the
[GitHub CLI](https://cli.github.com):

```sh
gh attestation verify focus-day-macos-arm64 --repo Tyler-Arciniaga/OSPSD-Team-4
```

(Use your file's name.) It must report that verification succeeded.

## Upgrade

Each release notes what changed in [CHANGELOG.md](../tui/CHANGELOG.md).
Check what you have with `focus-day --version`.

| Installed with | Upgrade |
| --- | --- |
| Homebrew | `brew update && brew upgrade focus-day` |
| Scoop | `scoop update focus-day` |
| uv | `uv tool upgrade focus-day-tui` |
| pipx | `pipx upgrade focus-day-tui` |
| Download | Download the new file, verify it again, replace the old one |

The service stays compatible with released versions of `focus-day` unless a
changelog entry says **Breaking**, with the oldest version that still works.

## Uninstall

| Installed with | Uninstall |
| --- | --- |
| Homebrew | `brew uninstall focus-day` |
| Scoop | `scoop uninstall focus-day` |
| uv | `uv tool uninstall focus-day-tui` |
| pipx | `pipx uninstall focus-day-tui` |
| Download | Delete the file |

Before you uninstall, run `focus-day --sign-out` to end this computer's
session and delete its saved sign-in. Your saved form values are in
`preferences.json` and `last-focus-day.json` in the app's state folder
([what it saves](../tui/README.md#what-it-saves)); deleting them is safe.
