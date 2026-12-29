import Darwin
import Foundation

/// Only the effective configuration of the relevant Codex launch can establish
/// that sqlite_home is absent. An empty environment or a missing config file
/// never establishes that fact. The app does not obtain such evidence yet.
enum CodexStateRoots {
  enum Configuration: Sendable {
    case unavailable
    case verifiedAbsent
    case resolved(String)
  }

  static let holdMessage = "Retirement and cleanup are on hold. The effective Codex home and SQLite location have not been verified. Preserve originals and partial copies."

  /// This source has no trusted launcher capture. No command-line option,
  /// environment variable, simulation result or old receipt enables retirement.
  static var liveConfiguration: Configuration { .unavailable }
  static var held: Bool {
    if case .unavailable = liveConfiguration { return true }
    return false
  }

  static func requireLiveContext() throws {
    if held { throw CodexPathSafety.ValidationError.stateUnknown }
  }

  /// Pure precedence calculation. A configuration path must already have
  /// been resolved by Codex. Never use the GUI's cwd for a relative env value.
  static func resolve(home: String, configuration: Configuration, sqliteEnvironment: String?,
                      launchDirectory: String?) throws -> [String] {
    func absolute(_ raw: String) throws -> String {
      guard raw.hasPrefix("/"), raw.count > 1, raw.utf8.count <= 4096,
            raw.rangeOfCharacter(from: .controlCharacters) == nil,
            raw.trimmingCharacters(in: .whitespacesAndNewlines) == raw,
            !raw.dropFirst().split(separator: "/", omittingEmptySubsequences: false)
              .contains(where: { $0 == "." || $0 == ".." || $0.isEmpty }) else {
        throw CodexPathSafety.ValidationError.stateUnknown
      }
      return raw
    }
    let base = try absolute(home)
    let database: String
    switch configuration {
    case .unavailable: throw CodexPathSafety.ValidationError.stateUnknown
    case .resolved(let path): database = try absolute(path)
    case .verifiedAbsent:
      guard let value = sqliteEnvironment else { return [base] }
      if value.hasPrefix("/") {
        database = try absolute(value)
      } else {
        guard let cwd = launchDirectory, !value.isEmpty, !value.hasPrefix("~"),
              value == value.trimmingCharacters(in: .whitespacesAndNewlines) else {
          throw CodexPathSafety.ValidationError.stateUnknown
        }
        database = try absolute(absolute(cwd) + "/" + value)
      }
    }
    return database == base ? [base] : [base, database]
  }
}

enum CodexPathSafety {
  enum ValidationError: LocalizedError {
    case invalidPath
    case unavailableSource(String)
    case unsafeRoot(String)
    case unreadablePath(String)
    case overlappingRoots(String, String)
    case protectedHome
    case sourceStillNeeded
    case stateUnknown

    var errorDescription: String? {
      switch self {
      case .invalidPath:
        return "Choose absolute source and destination folder paths without dot components."
      case .protectedHome:
        return "Keep Codex home, history and database files outside project transfers. Live Codex relocation is unavailable."
      case .stateUnknown:
        return CodexStateRoots.holdMessage
      case .sourceStillNeeded:
        return "Keep the original. Active projects, linked Git storage, missing Git metadata or uncertain paths prevent retirement. Use a separate preservation copy."
      case .unavailableSource(let path):
        return "The Codex source folder is unavailable: \(path). Mount or choose it before transfer."
      case .unsafeRoot(let path):
        return "The Codex transfer root is a symbolic link or is not a directory: \(path). Choose a physical folder."
      case .unreadablePath(let path):
        return "The Codex transfer path could not be resolved safely: \(path). Check its parent folder and permissions."
      case .overlappingRoots(let source, let destination):
        return "Codex source and destination overlap after resolving filesystem paths: \(source) and \(destination). Choose separate folders."
      }
    }
  }

  /// Validates the physical source and destination boundary before a Codex transfer.
  /// The source must exist; a destination may be created under a resolvable directory.
  /// Call again immediately before writes because mounted volumes and symlinks can change.
  nonisolated static func validate(sourcePath: String, destinationPath: String) throws {
    let source = try inspect(sourcePath, mustExist: true)
    let destination = try inspect(destinationPath, mustExist: false)
    if contains(source.physicalPath, destination.physicalPath)
        || contains(destination.physicalPath, source.physicalPath)
        || (source.leafIdentity.map { destination.ancestorIdentities.contains($0) } ?? false)
        || (destination.leafIdentity.map { source.ancestorIdentities.contains($0) } ?? false) {
      throw ValidationError.overlappingRoots(sourcePath, destinationPath)
    }
  }

  struct InspectedPath {
    let physicalPath: String
    let leafIdentity: String?
    let ancestorIdentities: Set<String>
    func overlaps(_ other: InspectedPath) -> Bool {
      CodexPathSafety.contains(physicalPath, other.physicalPath)
        || CodexPathSafety.contains(other.physicalPath, physicalPath)
        || (leafIdentity.map { other.ancestorIdentities.contains($0) } ?? false)
        || (other.leafIdentity.map { ancestorIdentities.contains($0) } ?? false)
    }
  }

  /// A project operation is never a home migration. Worktree projects under
  /// the home can be preserved separately, but never retired here.
  nonisolated static func protectHome(environment: [String: String], source: String,
                                      output: String, preservingOnly: Bool) throws {
    if !preservingOnly { try CodexStateRoots.requireLiveContext() }
    guard let location = CodexDiscoveryHome(environment: environment, fallback: NSHomeDirectory()) else {
      throw ValidationError.protectedHome
    }
    let roots: [String]
    if preservingOnly && CodexStateRoots.held {
      // Extra exclusion hints for preservation only. These cannot authorize
      // retirement. A relative SQLite hint lacks a known launcher cwd.
      roots = [location.root] + (environment["CODEX_SQLITE_HOME"].map { [$0] } ?? [])
    } else {
      roots = try CodexStateRoots.resolve(home: location.root, configuration: CodexStateRoots.liveConfiguration,
                                           sqliteEnvironment: environment["CODEX_SQLITE_HOME"], launchDirectory: nil)
    }
    let input = try inspect(source, mustExist: true)
    let target = try inspect(output, mustExist: false)
    for (index, root) in roots.enumerated() {
      let state = try inspect(root, mustExist: !preservingOnly)
      guard !state.overlaps(target) else { throw ValidationError.protectedHome }
      if state.overlaps(input) {
        guard index == 0, preservingOnly, input.physicalPath.hasPrefix(state.physicalPath + "/worktrees/") else {
          throw ValidationError.protectedHome
        }
      }
    }
  }

  enum Marker { case missing, directory, file, uncertain }

  /// Additional negative checks for Stage 1. A pass does not prove an
  /// independent Git repository or replace the Stage 3 checks.
  nonisolated static func retirementBlocked(hasGit: Bool, includeGit: Bool, active: Bool,
                                            probe: (String) -> Marker) -> Bool {
    guard !active, probe("") == .directory else { return true }
    switch probe("/.git") {
    case .missing: return hasGit
    case .file, .uncertain: return true
    case .directory: break
    }
    guard hasGit, includeGit, probe("/.git/HEAD") == .file,
          probe("/.git/objects") == .directory else { return true }
    for path in ["/.git/worktrees", "/.git/commondir", "/.git/gitdir"] {
      if probe(path) != .missing { return true }
    }
    switch probe("/.git/objects/info") {
    case .missing: return false
    case .directory:
      return probe("/.git/objects/info/alternates") != .missing ||
             probe("/.git/objects/info/http-alternates") != .missing
    default: return true
    }
  }

  nonisolated static func requireRetirable(_ project: CodexProjectEntry, path: String,
                                           includeGit: Bool) throws {
    try CodexStateRoots.requireLiveContext()
    let blocked = retirementBlocked(hasGit: project.hasGit, includeGit: includeGit,
                                    active: project.ideState == .active) { suffix in
      var entry = stat()
      guard lstat(path + suffix, &entry) == 0 else { return errno == ENOENT ? .missing : .uncertain }
      let kind = entry.st_mode & mode_t(S_IFMT)
      if kind == mode_t(S_IFDIR) { return .directory }
      return kind == mode_t(S_IFREG) ? .file : .uncertain
    }
    if blocked { throw ValidationError.sourceStillNeeded }
  }

  private nonisolated static func inspect(_ rawPath: String, mustExist: Bool) throws -> InspectedPath {
    guard rawPath.hasPrefix("/"),
          !rawPath.utf8.contains(0),
          !rawPath.split(separator: "/").contains(where: { $0 == "." || $0 == ".." }) else {
      throw ValidationError.invalidPath
    }
    let normalized = URL(fileURLWithPath: rawPath).standardizedFileURL.path
    let components = normalized.split(separator: "/").map(String.init)
    guard !components.isEmpty else { throw ValidationError.invalidPath }

    var rootEntry = stat()
    guard lstat("/", &rootEntry) == 0,
          (rootEntry.st_mode & mode_t(S_IFMT)) == mode_t(S_IFDIR) else {
      throw ValidationError.unreadablePath("/")
    }
    let rootIdentity = "\(rootEntry.st_dev):\(rootEntry.st_ino)"

    var cursor = ""
    var nearestExisting = "/"
    var missingComponents: [String] = []
    var identities: Set<String> = [rootIdentity]
    var leafIdentity: String?
    var nearestIdentity = rootIdentity

    for (index, component) in components.enumerated() {
      cursor += "/" + component
      if !missingComponents.isEmpty {
        missingComponents.append(component)
        continue
      }

      var entry = stat()
      if lstat(cursor, &entry) != 0 {
        if errno == ENOENT {
          missingComponents.append(component)
          continue
        }
        throw ValidationError.unreadablePath(cursor)
      }

      let isLeaf = index == components.count - 1
      if (entry.st_mode & mode_t(S_IFMT)) == mode_t(S_IFLNK) {
        if isLeaf { throw ValidationError.unsafeRoot(cursor) }
        var target = stat()
        guard stat(cursor, &target) == 0,
              (target.st_mode & mode_t(S_IFMT)) == mode_t(S_IFDIR) else {
          throw ValidationError.unreadablePath(cursor)
        }
        entry = target
      } else if (entry.st_mode & mode_t(S_IFMT)) != mode_t(S_IFDIR) {
        throw ValidationError.unsafeRoot(cursor)
      }

      nearestExisting = cursor
      let identity = "\(entry.st_dev):\(entry.st_ino)"
      identities.insert(identity)
      nearestIdentity = identity
      if isLeaf { leafIdentity = identity }
    }

    if mustExist && !missingComponents.isEmpty {
      throw ValidationError.unavailableSource(rawPath)
    }

    var buffer = [CChar](repeating: 0, count: Int(PATH_MAX))
    guard realpath(nearestExisting, &buffer) != nil else {
      throw ValidationError.unreadablePath(nearestExisting)
    }
    let resolvedAncestor = String(
      decoding: buffer.prefix(while: { $0 != 0 }).map { UInt8(bitPattern: $0) },
      as: UTF8.self
    )
    var resolvedEntry = stat()
    guard stat(resolvedAncestor, &resolvedEntry) == 0,
          "\(resolvedEntry.st_dev):\(resolvedEntry.st_ino)" == nearestIdentity else {
      throw ValidationError.unreadablePath(nearestExisting)
    }
    let physical = missingComponents.reduce(resolvedAncestor) { path, component in
      (path as NSString).appendingPathComponent(component)
    }
    return InspectedPath(
      physicalPath: URL(fileURLWithPath: physical).standardizedFileURL.path,
      leafIdentity: leafIdentity,
      ancestorIdentities: identities
    )
  }

  private nonisolated static func contains(_ parent: String, _ child: String) -> Bool {
    parent == child || parent == "/" || child.hasPrefix(parent + "/")
  }
}
