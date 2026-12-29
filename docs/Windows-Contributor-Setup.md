# Windows Contributor Setup

## Local Flow

Use this repo from Windows with:

- Visual Studio Code
- the integrated PowerShell terminal
- the Codex CLI already installed on the machine

Replace `C:\Code\CSA-iLEM` with the path of your reviewed checkout. Open it in VS Code.

```powershell
code C:\Code\CSA-iLEM
```

Inside the VS Code terminal:

```powershell
codex
```

That is the supported local Codex workflow for this repo. It does not depend on a separate VS Code extension.

## Recommended First Commands

Run the repo-local installer:

```powershell
cd C:\Code\CSA-iLEM
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

If your shell starts somewhere else, use the full path:

```powershell
powershell -ExecutionPolicy Bypass -File C:\Code\CSA-iLEM\install.ps1
```

Check the local CLI:

```powershell
cd C:\Code\CSA-iLEM
powershell -ExecutionPolicy Bypass -File .\CSA-iEM.ps1 --version
powershell -ExecutionPolicy Bypass -File .\CSA-iEM.ps1 --help
```

For remote installs and updates, follow the [archive verification requirements](../README.md#remote-installer-requirements). Set `CSA_COMMIT` and `CSA_ZIP_SHA256` in the current PowerShell environment before running the updater.

```powershell
csa-iem-update --ref "$env:CSA_COMMIT" --archive-sha256 "$env:CSA_ZIP_SHA256"
```

The remote updater requires an exact commit and the SHA-256 of the complete ZIP from an independent trusted release record. For local checkout changes, run `install.ps1` from the checkout instead.

Browse imported projects with the saved workspace roots:

```powershell
cd C:\Code\CSA-iLEM
powershell -ExecutionPolicy Bypass -File .\CSA-iEM.ps1 --browse-projects --use-current-root
```

Safe cleanup example:

```powershell
cd C:\Code\CSA-iLEM
powershell -ExecutionPolicy Bypass -File .\CSA-iEM.ps1 --repo OWNER/REPO --all --dry-run --yes
```

## VS Code Tasks

This repo ships these tasks:

- `CSA-iEM: Install Windows`
- `CSA-iEM: Update Windows Install`
- `CSA-iEM: CLI Version`
- `CSA-iEM: CLI Help`
- `CSA-iEM: Open Project Browser`
- `CSA-iEM: Cleanup Dry Run Example`

Open them from `Terminal > Run Task`.

## Workspace Model

The public Windows model is now:

- `Code`: plain repo clones
- `Import`: Codespaces exports, zip drops, and staging
- `Runtime`: devcontainers, reports, logs, backups, and runners

Default roots:

- `%USERPROFILE%\\CSA-iEM\\Code`
- `%USERPROFILE%\\CSA-iEM\\Import`
- `%USERPROFILE%\\CSA-iEM\\Runtime`
