import Foundation
import SwiftUI

/// Select one home consistently for discovery. No creation, resolution of
/// aliases or changes to CODEX_HOME, the registry or historical records.
struct CodexDiscoveryHome: Equatable, Sendable {
  let root: String
  var sessions: String { root + "/sessions" }
  var worktrees: String { root + "/worktrees" }
  var registry: String { root + "/.codex-global-state.json" }

  init?(environment: [String: String], fallback: String) {
    let home = environment["HOME"] ?? fallback
    let configured = environment["CODEX_HOME"] ?? ""
    let path: String
    if configured.isEmpty {
      guard !home.isEmpty, home != "/" else { return nil }
      path = (home.hasSuffix("/") ? String(home.dropLast()) : home) + "/.codex"
    } else if configured.hasPrefix("~/") {
      guard !home.isEmpty, home != "/" else { return nil }
      path = (home.hasSuffix("/") ? String(home.dropLast()) : home) + String(configured.dropFirst())
    } else {
      path = configured
    }
    let value = path.hasSuffix("/") ? String(path.dropLast()) : path
    guard value.hasPrefix("/"), value.count > 1, value.utf8.count <= 4096,
          value.rangeOfCharacter(from: .controlCharacters) == nil,
          !value.dropFirst().split(separator: "/", omittingEmptySubsequences: false)
            .contains(where: { $0.isEmpty || $0 == "." || $0 == ".." }) else { return nil }
    root = value
  }
}

/// Only fixed fixture names and a review fingerprint cross the child pipe.
/// This has no entry point to the project transfer or cleanup machinery.
enum CodexRehearsal {
  enum Scope: String, CaseIterable, Sendable {
    case both, projects, home
    var label: String {
      switch self {
      case .both: return "Both"
      case .projects: return "Project checkouts"
      case .home: return "Codex home"
      }
    }
    var scenarios: [(String, String)] {
      var choices = [
        ("complete", "Complete candidate"), ("stopped", "Operator stop"),
        ("partial", "Existing partial copy"), ("capacity", "Insufficient space"),
        ("replaced", "Target identity changes"), ("stale", "Exit 23 and stale comparison"),
        ("changed", "Source changes"), ("mismatch", "Readback mismatch"),
        ("damaged", "Filesystem failure despite matching bytes"),
        ("unknown-settings", "Unverified effective settings"),
        ("relative-unknown", "Missing Codex launch directory"),
        ("state-overlap", "SQLite root inside a project")
      ]
      if self != .home {
        choices += [("external", "External Git owner"), ("renamed", "Old volume name"),
                    ("backlink", "Stale Git backlink"), ("alternates", "Shared Git objects"),
                    ("collision", "Case collision")]
      }
      if self != .projects {
        choices += [("writer", "Active Codex writer"), ("wal", "Pending database journal"),
                    ("index", "Inconsistent session index"), ("missing", "Missing archive"),
                    ("unknown", "Unclassified home data"),
                    ("separate", "Separate SQLite configuration overrides environment"),
                    ("relative", "SQLite location relative to launch directory"),
                    ("separate-wal", "Separate database with a pending journal")]
      }
      return choices
    }
  }

  struct Report: Decodable, Sendable {
    let simulated, migrationAllowed, cleanupAllowed: Bool
    let scope, scenario, phase, message: String
    let plan: String?
    let entries, staged, checked, bytes, sessions, history: Int
    let git, state, readback, sourceCheck, rollback: String

    func matches(_ selected: Scope, _ example: String, reviewed: Bool) -> Bool {
      guard simulated, !migrationAllowed, !cleanupAllowed,
            scope == selected.rawValue, scenario == example,
            staged >= 0, staged <= entries, checked >= 0,
            checked <= staged, entries >= 0, bytes >= 0, sessions >= 0, history >= 0 else { return false }
      switch phase {
      case "review": return !reviewed && staged == 0 && CodexRehearsal.valid(plan)
      case "rehearsed":
        return reviewed && plan == nil && entries > 0 && entries == checked &&
          sourceCheck == "stable" && readback == "matched"
      case "blocked": return plan == nil
      case "stopped", "unverified": return reviewed && plan == nil
      default: return false
      }
    }
  }

  static func valid(_ value: String?) -> Bool {
    guard let value, value.utf8.count == 64 else { return false }
    return value.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
  }

  static func run(script: String, scope: Scope, scenario: String, plan: String?) -> Report? {
    guard scope.scenarios.contains(where: { $0.0 == scenario }), plan == nil || valid(plan) else { return nil }
    let child = Process()
    let output = Pipe()
    child.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    child.arguments = ["-I", "-B", "-S", script, scope.rawValue, scenario] + (plan.map { [$0] } ?? [])
    child.environment = ["PATH": "/usr/bin:/bin", "LC_ALL": "C"]
    child.currentDirectoryURL = URL(fileURLWithPath: "/")
    child.standardInput = FileHandle.nullDevice
    child.standardOutput = output
    child.standardError = FileHandle.nullDevice
    let reader = output.fileHandleForReading
    defer { try? reader.close() }
    do {
      try child.run()
      let timeout = DispatchWorkItem { if child.isRunning { child.terminate() } }
      DispatchQueue.global().asyncAfter(deadline: .now() + 10, execute: timeout)
      defer { timeout.cancel() }
      var data = Data()
      while let next = try reader.read(upToCount: 4096), !next.isEmpty {
        guard data.count + next.count <= 8192 else {
          if child.isRunning { child.terminate() }
          return nil
        }
        data.append(next)
      }
      child.waitUntilExit()
      guard child.terminationReason == .exit, child.terminationStatus == 0,
            let result = try? JSONDecoder().decode(Report.self, from: data),
            result.matches(scope, scenario, reviewed: plan != nil) else { return nil }
      return result
    } catch {
      if child.isRunning { child.terminate() }
      return nil
    }
  }
}

@MainActor
struct CodexRelocationPanel: View {
  @State private var scope = CodexRehearsal.Scope.both
  @State private var scenario = "complete"
  @State private var result: CodexRehearsal.Report?
  @State private var request: UUID?
  @State private var failed = false

  private func clear() {
    request = nil
    failed = false
    result = nil
  }

  private func run(_ plan: String? = nil) {
    guard request == nil else { return }
    if let plan {
      guard let old = result, old.matches(scope, scenario, reviewed: false),
            old.phase == "review", plan == old.plan else { return }
    }
    clear()
    let current = UUID()
    request = current
    let script = DriveCloneModel.helperDirectory.appendingPathComponent("csa_relocation.py").path
    let selection = scope, example = scenario
    Task {
      let evidence = await Task.detached(priority: .userInitiated) {
        CodexRehearsal.run(script: script, scope: selection, scenario: example, plan: plan)
      }.value
      guard request == current, scope == selection, scenario == example else { return }
      request = nil
      result = evidence
      failed = evidence == nil
    }
  }

  var body: some View {
    PanelCard(title: "Codex relocation rehearsal",
              subtitle: "Synthetic data only. Live migration, path changes and cleanup are unavailable here.") {
      Text("Compare a main checkout and linked worktree, a Codex home with active and archived sessions, or both. The rehearsal uses no personal files, credentials or live databases.")
      if CodexStateRoots.held { Text(CodexStateRoots.holdMessage).foregroundStyle(.orange) }
      Picker("Scope", selection: $scope) {
        ForEach(CodexRehearsal.Scope.allCases, id: \.self) { option in
          Text(option.label).tag(option)
        }
      }.pickerStyle(.segmented)
        .onChange(of: scope) { _ in
          scenario = "complete"
          clear()
        }
      Picker("Scenario", selection: $scenario) {
        ForEach(scope.scenarios, id: \.0) { choice in Text(choice.1).tag(choice.0) }
      }.onChange(of: scenario) { _ in clear() }
      HStack {
        Button("Review example") { run() }
        if let result, result.phase == "review", let plan = result.plan {
          Button("Rehearse and roll back") { run(plan) }.buttonStyle(.borderedProminent)
        }
        if request != nil { ProgressView().controlSize(.small) }
      }.disabled(request != nil)
      if let result {
        Text("Simulation · \(result.phase.capitalized)").font(.headline)
        Text(result.message)
        Text("Inventory \(result.entries) entries · \(result.bytes) bytes · \(result.staged) staged · \(result.checked) checked")
        if scope != .home { Text("Git · \(result.git)") }
        if scope != .projects {
          Text("Home · \(result.state) · \(result.sessions) sessions · \(result.history) history entries")
        }
        Text("Readback · \(result.readback)     Source · \(result.sourceCheck)")
        Text("Rollback · \(result.rollback)")
      } else if failed {
        Text("No valid simulation result. Check the bundled helper. Nothing was authorized.")
          .foregroundStyle(.orange)
      }
      Text("Folder links are projected in memory. The database is a stand-in. Keep original data and partial copies. A rehearsal cannot authorize any transfer below.").font(.caption)
    }
    .onDisappear { clear() }
  }
}
