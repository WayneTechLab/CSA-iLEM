# Windows 11 Admin Shell Notes

The public `0.8.0` source includes the PowerShell CLI and notification-area companion. [GitHub Releases](https://github.com/WayneTechLab/CSA-iLEM/releases) has no downloadable native Windows installer at this review.

The Windows path is intended for:
- Windows Terminal
- PowerShell
- Administrator shell sessions when installing dependencies or services

## Main Windows Commands

Start in a regular PowerShell session in the root of a reviewed checkout. Elevate only for a dependency or service that needs it. Keep a separate rollback copy before replacing an installation. The installer can remove older versions it recognizes as its own.

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

For remote installs and updates, follow the [archive verification requirements](../README.md#remote-installer-requirements). Set `CSA_COMMIT` and `CSA_ZIP_SHA256` in the current PowerShell environment from the trusted record. Choose one operation.

```powershell
# First install using the reviewed script
powershell -ExecutionPolicy Bypass -File .\install-remote.ps1 --ref "$env:CSA_COMMIT" --archive-sha256 "$env:CSA_ZIP_SHA256"

# Later update using the installed command
csa-iem-update --ref "$env:CSA_COMMIT" --archive-sha256 "$env:CSA_ZIP_SHA256"
```

Open a new PowerShell window to check command resolution and the installed version.

```powershell
Get-Command csa-iem
csa-iem --version
csa-iem-update --help
```

The Windows notification-area tray includes runner start/stop/restart controls, `Stop All Active Runners`, and GitHub Billing shortcuts. Use `csa-iem --billing-report` for the matching CLI report. GitHub organization billing data may require a token with organization billing access.

Use `openproj` to browse an installed workspace. Review uncommitted changes before refreshing any local development checkout.

Windows command lookup is case-insensitive, so these also resolve to the same installed CLI:

```powershell
CSA-IEM --version
CSA-iEM --version
```

## Windows Scope

The Windows backend supports:
- preflight scans
- GitHub CLI authentication checks
- local repo import into `Code`, staging into `Import`, and runtime prep in `Runtime`
- starter devcontainer generation
- quick devcontainer startup checks
- repo-level self-hosted Windows runner install and service start
- workflow patching to self-hosted Windows labels
- repo-scoped GitHub cleanup actions
- local project browsing with VS Code and File Explorer
- Stage 2 GitHub-identity preflight and selected/Full Auto reconciliation into canonical workspace roots
- Stage 2 notification-area controls for preflight, confirmed Full Auto, and opening source/managed folders
- Stage 3 receipt preflight, verified source/temp cleanup, reports and audit receipts, plus notification-area preflight, temp-only cleanup, and double-confirmed full cleanup

For a reviewed test workspace, use preflight first. These operations can write reports.

```powershell
csa-iem stage2 --source "E:\Staging" --managed-root "E:\CSA-iEM" --preflight --all
csa-iem stage3 --source "E:\Staging" --managed-root "E:\CSA-iEM" --preflight --all --cleanup-all-verified-temp
```

Windows offers permanent source deletion in Stage 2. The macOS Stage 2 script rejects that option. Leave retirement, deletion, overwrite and transaction cleanup off during review. Read the [transfer checklist](./Help-Center.md#before-moving-a-codex-project) before changing any workspace.

## Current Windows Defaults

Generic default workspace roots:
- `Code`: `~/CSA-iEM/Code`
- `Import`: `~/CSA-iEM/Import`
- `Runtime`: `~/CSA-iEM/Runtime`

`--single-root PATH` is still supported as a compatibility shortcut and expands to those three subfolders under the chosen base path.

This keeps the public Windows setup generic while still allowing custom roots.

## Windows Dependency Bootstrap

Optional installation is off by default. With `--with-deps`, the installer can bootstrap these tools.
- `git`
- `gh`
- `node`
- `code`
- `docker`
- `devcontainer`

It uses `winget` for system packages and `npm` for the Dev Containers CLI.

## Current Windows Limits

The macOS SwiftUI GUI is still macOS-only.

Windows today is a PowerShell-first implementation. The goal is to keep the same operator model as macOS, but the native desktop GUI layer is not part of this Windows release yet.

Contributor setup for local Windows work lives in:

- [`docs/Windows-Contributor-Setup.md`](./Windows-Contributor-Setup.md)
