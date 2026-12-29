# Drive Cloning and Codex CLI

This describes local macOS source under review. It has synthetic regression coverage. The native build, integration with a running window and packaging still require validation.

**Physical APFS replication is unavailable.** The APFS option reviews eligibility for external data-volume replication only. There is no physical start button, erase authorization or runtime override. A review transfers zero files.

## File workflow

1. Select an original folder and an empty folder on a different physical external APFS drive. Preserve all previous attempts, including partial copies. Keep the source quiescent.
2. Preview. Check the source and target volume UUIDs, underlying store UUIDs, disk numbers, chosen folders, logical byte count, free space and exclusions. Renaming or swapping media invalidates the reviewed identity.
3. The file workflow requires the displayed `COPY` phrase bound to the target UUID and plan fingerprint. The helper re-reads the source, resolves both identities again and checks free space with a 1 GiB reserve. It creates a fresh directory using exclusive file creation. It never merges into an old attempt.
4. Stop requests leave the partial result intact. A lost controller or a missing terminal response leaves uncertainty. Nothing auto-resumes, repairs, retires the source or authorizes cleanup.
5. Inspect the separate outcomes below. The optional **Copy result as JSON** action places the full receipt on the system clipboard. It can contain disk identifiers and hashes. Keep it private. The live bridge uses a much smaller summary.

Unsupported inputs include internal or startup media, virtual disks, nested mounts, ambiguous or multiple physical stores, grouped or role-bearing volumes, non-APFS filesystems, unavailable placeholders, special files and empty file inventories. Symlinks are preserved as links. Hidden files and dependency trees are in scope. At volume roots the scan excludes only `.fseventsd`, `.Spotlight-V100`, `.Trashes`, `.TemporaryItems` and `.DocumentRevisions-V100`. The review lists excluded entries.

The file check covers relative paths, types, regular-file bytes, link targets, directory and regular-file modes, modification times and extended attributes below the chosen root. The root itself is a new private folder. No equivalence claim covers ownership, ACLs, hard-link topology, link metadata, snapshots, sparse allocation, Git independence, partition tables or bootability. The checks are observations during independent scans. They cannot freeze a writable source or guarantee later media health.

## Offline image and simulator

**Offline image** reads a single regular `.img` or `.raw` file on an external APFS volume. The destination is a new `.raw` file in an empty folder on a different eligible external APFS drive. The operator must establish that the image is raw, unmounted and quiescent. The acknowledgement cannot lock out another writer. Recheck that condition after any interruption.

| Scope | What is copied |
| --- | --- |
| Full disk image | Every byte in the input file, including gaps, free space and potentially deleted data. |
| Volume image | All bytes of the supplied volume image. No partition map is constructed. |
| One partition | The selected range of a primary MBR or GPT partition using the reviewed sector size and slot. |

Check sector size (512 or 4096), offset, byte count, destination name and copy phrase. The parser checks extents for overlap, validates both GPT header and array checksums and requires matching entries. Extended and hybrid maps are unsupported. Treat APFS, HFS+, NTFS, exFAT, FAT, ext, XFS, BitLocker and LUKS signatures as hints only. Bus labels describe the reported connection. Neither label establishes device identity or grants support for a host filesystem. An image match covers the selected bytes alone. No decryption, repair, device restore or boot validation is performed.

**Simulator** uses in-memory inputs. Its ten scenarios cover a whole image, 4K sectors, a shared physical device, low capacity, a disappearing destination, an operator stop, a stale comparison after exit 23, a failed APFS check, a dependent Git checkout and a digest mismatch. Simulated results stay out of live verification summaries.

## How to read the result

| Signal | Evidence and limits |
| --- | --- |
| Transfer | A zero exit means the transfer returned success. Percentage and copied-file counts cannot establish a match. |
| Readback | The destination is reopened and hashed independently. Files read can exceed files verified. An error, count difference or digest mismatch leaves verification incomplete. |
| Source stability | The reviewed source is hashed again and identities checked. Verified file counts remain zero until the required comparisons succeed. |
| Filesystem | The file workflow leaves filesystem integrity unchecked. The disabled physical path has a separate non-repairing check and cannot report success if it fails. |
| Dependencies | Review Git pointer files, worktree or alternate storage references, absolute paths and hard links. Even a clean warning count cannot certify a standalone checkout. |

The regression cases distinguish storage loss during a transfer (receiver exit 11) from a deliberate operator stop and a later attachment timeout. A 5 TB replication finished before a destination APFS object-map checksum failure. A selected 7,177-file checkout matched within its scope while depending on its old Git location, and a volume rename broke absolute references. A separate truncated handoff reported transfer and comparison exit 23, a stale source handle and zero independent file checks despite a 100% indicator. Keep all originals and partials. No cause of that last failure is inferred from progress alone.

### Physical boundary

A future external APFS data-volume route would require distinct stable disk and store identities, exclusion of all startup backing stores, single-volume containers, a read-only source, an empty snapshot-free target, adequate capacity, a fresh review and explicit destructive confirmation bound to that plan. No partition map, sibling volumes, startup recovery or bootable clone is covered.

The native adapter has a hard stop before physical execution. A preflight UUID check cannot hold the target exclusively across a privileged Apple Software Restore handoff. The design also needs independent validation of cancellation, restored-volume rediscovery by backing store after UUID changes, non-repairing filesystem inspection, content readback and source stability. There is no supported bypass. Keep hardware execution disabled.

## Codex access

### Requests to a running macOS window

Use only after native validation with a matching app and CLI. In **Drive Cloning**, open the Codex CLI panel. Access starts off. Optionally enable the verification or counts scopes, open the ten-minute window and run the displayed command from the matching checkout. It has the form `./csa-iem codex-app ADDRESS`. This launches Codex with [per-invocation configuration](https://developers.openai.com/codex/cli/reference/). For an existing MCP host, the stdio adapter command is `./csa-iem mcp-app ADDRESS`. No persistent MCP registration is required.

Codex speaks [MCP over stdio](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports) to the adapter. For each tool call the adapter sends an integer operation ID with zero payload over a [local macOS message port](https://developer.apple.com/documentation/CoreFoundation/CFMessagePort). A child relay passes the operation and a request number to the window over private pipes. Only the app can calculate the live result from its current in-memory models. No background scan, Git command, file copy, path lookup, network listener or credentials are needed by this bridge.

**Caller identity is unverified.** Any local process able to reach the port may ask, including one that imitates a legitimate request. The address and request number provide routing and correlation only. Neither endpoint proves the other process's identity. An unexpected request could arrive when you expect a similar one. Deny uncertain requests and close the session. A summary could reach a different local caller if you approve their request. Keep access off on untrusted machines. A response does not authorize any storage action.

| Live tool | Permission required for each call |
| --- | --- |
| `csa_live_status` | Approve workflow type and busy, stopping and availability flags. |
| `csa_live_verification` | Opt into evidence and approve phase, exit codes, counts, comparison flags, filesystem status and dependencies. |
| `csa_live_inventory` | Opt into counts and approve loaded project, split checkout, bounded snapshot and incident totals. |
| `csa_live_coverage` | Opt into counts and approve a comparison of loaded Codex paths to Code and Runtime. Returns distinct counts, with possible overlap between the two locations. |

All four tools take no arguments. Loaded counts may be stale or empty. A path match uses string equality in memory and cannot establish a device identity. The bridge excludes names, file contents, paths, disk IDs, credentials, confirmation phrases, free text and hashes. It cannot refresh, stop, start or approve jobs.

The UI binds each button and timeout to one prompt instance. A stale click cannot consume the next prompt, even if a new session repeats a request number. The window rejects unanswered prompts after 25 seconds. The relay independently limits a request to 30 seconds and rejects stale replies. Leaving Drive Cloning, ending the session or reaching ten minutes revokes access. Closing Codex alone leaves the app's request window open until it is ended or expires. Start a fresh session after disconnection. Live errors never fall back to standalone results.

### Standalone engine

`./csa-iem mcp` starts the independent stdio process. `./csa-iem codex-standalone` supplies that process to a single Codex invocation. Neither contacts the GUI. By default only `csa_app_info` and `csa_clone_assess` are offered. The latter classifies supplied evidence and never proves a copy or approves cleanup. Example synthetic input:

```json
{"mode":"apfs","copyExit":0,"integrity":"failed","checked":0}
```

An optional pair of operator-provided source and target arguments enables standalone read-only `csa_clone_preview` and `csa_clone_compare` for those fixed folders only. This mode inspects storage directly. It is outside the live window's grants. Do not supply real paths during synthetic testing. The preview expects an empty destination and the comparison expects the actual copied tree. Neither tool accepts caller-selected paths over RPC.

## Validation boundaries

The isolated Python suites use in-memory file descriptors, mocked storage adapters, simulated message ports and synthetic GUI decisions.

```sh
/usr/bin/python3 -I -S -B Tests/test_drive_clone.py
/usr/bin/python3 -I -S -B Tests/test_image_clone.py
/usr/bin/python3 -I -S -B Tests/test_codex_live.py
/usr/bin/python3 -I -S -B Tests/test_build_paths.py
/usr/bin/python3 -I -S -B Tests/test_codex_relocation.py
```

Run these suites under write and network denial. The build-path suite substitutes an in-memory directory model and a simulated exclusive rename. It demonstrates that a late move can allow a write before a failure, and that moving away and back can escape detection. See [build and installer boundaries](macOS-App-Notes.md#build-and-installer-boundaries). The tests never invoke the builder or installer.

The native test source covers the same SwiftUI approval actions, revocation, serial reuse, redaction and path matching. Native XCTest execution, a GUI-to-Codex exchange, approval timing under event delivery, session shutdown, packaging and installer behavior remain separate acceptance checks. Run them only in a permitted isolated build location with a disposable profile and simulated storage. Do not infer physical drive readiness from those tests.
