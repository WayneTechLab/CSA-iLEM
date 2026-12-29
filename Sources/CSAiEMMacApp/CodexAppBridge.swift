import AppKit
import Combine
import SwiftUI

/// The only cross-process input is one of these message IDs with zero bytes.
/// Keep the wire contract in sync with OPERATIONS in csa_live.py.
enum AppRead: Int32 {
  case status = 1, verification = 2, inventory = 3, coverage = 4

  var needsInventory: Bool { self == .inventory || self == .coverage }

  static func allowed(id: Int32, evidence: Bool, inventory: Bool, active: Bool) -> AppRead? {
    guard active, let op = AppRead(rawValue: id), op != .verification || evidence,
          !op.needsInventory || inventory else { return nil }
    return op
  }

  /// Exact spelling in the current app model. No filesystem lookups or path expansion.
  static func coverage(code: [String], runtime: [String], codex: [String]) -> [String: Int] {
    let left = Set(code.filter { !$0.isEmpty })
    let right = Set(runtime.filter { !$0.isEmpty })
    let loaded = Set(codex.filter { !$0.isEmpty })
    return [
      "codexRoots": loaded.count,
      "matchesCode": loaded.intersection(left).count,
      "matchesRuntime": loaded.intersection(right).count,
      "unmatched": loaded.subtracting(left.union(right)).count
    ]
  }

  /// Never encode the full report, workflow status text, paths, disk identities,
  /// Git details, checksums, or any part of the confirmation.
  @MainActor static func evidence(_ report: DriveCloneModel.Report?) -> [String: Any] {
    // Never project a demonstration as evidence from a real job.
    if report?.simulated == true { return evidence(nil) }
    var result: [String: Any] = [
      "phase": report?.phase ?? "idle", "integrity": report?.integrity ?? "unchecked",
      "verifiedFiles": report?.verifiedFiles ?? 0,
      "gitIndependence": "unverified", "cleanupAllowed": false
    ]
    result["files"] = report?.files
    result["copied"] = report?.copied
    result["checked"] = report?.checked
    result["dependencies"] = report?.dependencies
    result["copyExit"] = report?.copyExit
    result["compareExit"] = report?.compareExit
    result["digestMatched"] = report?.digestMatched
    result["sourceStable"] = report?.sourceStable
    return result
  }
}

/// Each displayed prompt has its own lifetime, even when another session
/// repeats the same serial and operation. Buttons and timeouts hold that prompt.
@MainActor
final class AppApprovalGate: ObservableObject {
  final class Prompt: Identifiable {
    let serial: Int
    let operation: AppRead
    let deadline: ContinuousClock.Instant

    fileprivate init(serial: Int, operation: AppRead, deadline: ContinuousClock.Instant) {
      self.serial = serial
      self.operation = operation
      self.deadline = deadline
    }
  }

  @Published private(set) var pending: Prompt?
  private var completion: ((Prompt, Bool) -> Void)?
  private var expiry: Task<Void, Never>?

  func present(serial: Int, operation: AppRead, sessionEnd: ContinuousClock.Instant,
               reply: @escaping (Prompt, Bool) -> Void) -> Bool {
    let now = ContinuousClock.now
    guard pending == nil, now < sessionEnd else { return false }
    let prompt = Prompt(serial: serial, operation: operation,
                        deadline: min(now.advanced(by: .seconds(25)), sessionEnd))
    completion = reply
    pending = prompt
    expiry = Task { [weak self] in
      do { try await ContinuousClock().sleep(until: prompt.deadline) } catch { return }
      self?.answer(prompt, approve: false)
    }
    return true
  }

  func action(for prompt: Prompt, approve: Bool) -> () -> Void {
    { [weak self, prompt] in self?.answer(prompt, approve: approve) }
  }

  private func answer(_ prompt: Prompt, approve: Bool) {
    // Mismatches must not even cancel the current request's timer.
    guard pending === prompt, let reply = completion else { return }
    invalidate()
    reply(prompt, approve && ContinuousClock.now < prompt.deadline)
  }

  func invalidate() {
    expiry?.cancel()
    expiry = nil
    completion = nil
    pending = nil
  }
}

/// Only the helper holds a local port. It cannot read the model. A summary is
/// computed here after the user permits one request, then goes down the private
/// child pipe. Never use a routing label, PID, or request number as proof of caller.
@MainActor
final class CodexAppBridge: ObservableObject {
  private struct Message: Decodable {
    var address: String?
    var id: Int?
    var op: Int32?
  }

  @Published private(set) var address: String?
  @Published private(set) var notice = ""
  let approval = AppApprovalGate()
  @Published private(set) var active = false
  @Published private(set) var includesEvidence = false
  @Published private(set) var includesInventory = false
  private weak var workspace: CleanupViewModel?
  private weak var clone: DriveCloneModel?
  private var child: Process?
  private var pipe: Pipe?
  private var deadline: ContinuousClock.Instant?
  private var requestID = 0
  private var expiry: Task<Void, Never>?

  func start(workspace: CleanupViewModel, clone: DriveCloneModel, evidence: Bool, inventory: Bool) {
    guard !active else { return }
    let script = DriveCloneModel.helperDirectory.appendingPathComponent("csa_live.py")
    let worker = Process(), input = Pipe(), output = Pipe()
    worker.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    worker.arguments = ["-I", "-B", "-S", script.path, "--app-port", evidence ? "1" : "0", inventory ? "1" : "0"]
    worker.currentDirectoryURL = URL(fileURLWithPath: "/")
    worker.environment = ["PATH": "/usr/bin:/bin", "LC_ALL": "C"]
    worker.standardInput = input
    worker.standardOutput = output
    worker.standardError = FileHandle.nullDevice
    do { try worker.run() } catch {
      notice = "Cannot start the local relay. Access is off."
      return
    }
    self.workspace = workspace
    self.clone = clone
    pipe = input
    child = worker
    requestID = 0
    active = true
    includesEvidence = evidence
    includesInventory = inventory
    deadline = ContinuousClock.now.advanced(by: .seconds(600))
    notice = "Starting local message port…"
    expiry = Task { [weak self] in
      do { try await Task.sleep(for: .seconds(600)) } catch { return }
      self?.stop()
    }
    Task { [weak self] in
      do {
        for try await line in output.fileHandleForReading.bytes.lines {
          guard let self, self.child === worker else { return }
          guard line.utf8.count <= 128 else { break }
          let message = try JSONDecoder().decode(Message.self, from: Data(line.utf8))
          guard self.receive(message) else { break }
        }
      } catch { /* Treat a damaged pipe as revocation. */ }
      guard let self, self.child === worker else { return }
      self.stop()
      self.notice = "Local relay unavailable or timed out. Access is off."
    }
  }

  private func receive(_ message: Message) -> Bool {
    guard active, let deadline, ContinuousClock.now < deadline, approval.pending == nil else { return false }
    if let label = message.address {
      guard address == nil, message.op == nil, message.id == nil,
            label.range(of: #"^[1-9][0-9]{0,9}\.[1-9][0-9]{0,19}$"#, options: .regularExpression) != nil
      else { return false }
      address = label
      notice = "Waiting for requests. No data has been shared."
      return true
    }
    guard address != nil, let id = message.id, id == requestID + 1,
          let code = message.op, let op = AppRead.allowed(id: code, evidence: includesEvidence,
            inventory: includesInventory, active: active) else { return false }
    requestID = id
    notice = "Unverified local caller. Deny if you did not just request this read."
    return approval.present(serial: id, operation: op, sessionEnd: deadline) { [weak self] prompt, approved in
      self?.reply(to: prompt, approved: approved)
    }
  }

  private func reply(to prompt: AppApprovalGate.Prompt, approved: Bool) {
    guard active, prompt.serial == requestID, let pipe, let deadline,
          let workspace, let clone, ContinuousClock.now < deadline else { stop(); return }
    let operation = prompt.operation
    var fields: [String: Any] = [:]
    if approved {
      switch operation {
      case .status:
        fields = [
          "workflow": clone.mode.rawValue, "running": clone.running, "stopping": clone.stopping,
          "workspaceBusy": workspace.activeOperationLabel != nil || workspace.isRunningCodexTransfer,
          "physicalReplicationAvailable": false
        ]
      case .verification:
        fields = AppRead.evidence(clone.result)
      case .inventory:
        fields = [
          "localProjects": workspace.localProjects.count, "codexProjects": workspace.codexProjects.count,
          "splitProjects": workspace.localProjects.filter { $0.locationLabel == "split" }.count,
          "boundedSnapshots": workspace.codexProjects.filter { $0.snapshot.truncated }.count,
          "incidents": workspace.incidents.count
        ]
      case .coverage:
        fields = AppRead.coverage(code: workspace.localProjects.compactMap(\.codePath),
                                  runtime: workspace.localProjects.compactMap(\.runtimePath),
                                  codex: workspace.codexProjects.map(\.path))
      }
    }
    let reply: [String: Any] = [
      "id": prompt.serial, "op": operation.rawValue, "approved": approved, "summary": fields
    ]
    do {
      var data = try JSONSerialization.data(withJSONObject: reply)
      data.append(10)
      guard data.count <= 2048, ContinuousClock.now < deadline,
            !approved || ContinuousClock.now < prompt.deadline else { stop(); return }
      try pipe.fileHandleForWriting.write(contentsOf: data)
      notice = "\(approved ? "Approved once" : "Denied")  ·  \(operation)  ·  request \(requestID)"
    } catch { stop() }
  }

  func stop() {
    deadline = nil
    approval.invalidate()
    expiry?.cancel()
    expiry = nil
    try? pipe?.fileHandleForWriting.close()
    if let child, child.isRunning { child.terminate() }
    pipe = nil
    child = nil
    workspace = nil
    clone = nil
    address = nil
    active = false
    includesEvidence = false
    includesInventory = false
    notice = "Session ended. Access is off."
  }
}

private struct AppApprovalButtons: View {
  @ObservedObject var gate: AppApprovalGate

  private func scope(_ op: AppRead) -> String {
    switch op {
    case .status: return "Workflow type and busy flags"
    case .verification: return "Verification phase, file counts, exit codes, integrity and dependency flags"
    case .inventory: return "Loaded project, split checkout, bounded snapshot and incident counts"
    case .coverage: return "Counts of loaded Codex paths matching Code and Runtime"
    }
  }

  var body: some View {
    if let prompt = gate.pending {
      VStack(alignment: .leading) {
        Label("Unverified caller · request \(prompt.serial) · \(scope(prompt.operation))",
              systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
        Text("Approve only your expected request. This prompt expires in 25 seconds.")
        HStack {
          Button("Deny", action: gate.action(for: prompt, approve: false))
          Button("Share this summary once", action: gate.action(for: prompt, approve: true))
        }
      }.id(prompt.id)
    }
  }
}

struct CodexAppBridgePanel: View {
  @StateObject private var bridge = CodexAppBridge()
  @State private var shareEvidence = false
  @State private var shareCounts = false
  let workspace: CleanupViewModel
  let clone: DriveCloneModel

  var body: some View {
    PanelCard(title: "Codex CLI · running app", subtitle: "Read one summary at a time. Each request requires approval here.") {
      Text("Any local process that can reach this Mac’s message port can ask. The address routes requests. It cannot prove the caller is Codex. No paths, names, disk IDs, commands, scans, copies or erase approvals.")
      if bridge.active {
        AppApprovalButtons(gate: bridge.approval)
        if let address = bridge.address {
          Text("Run in this version’s source directory. The port closes after ten minutes or when you leave Drive Cloning. Quitting the CLI alone does not close it.")
          Text("./csa-iem codex-app \(address)").textSelection(.enabled)
            .font(.system(.body, design: .monospaced))
        }
        Text("Allowed requests  ·  workflow" + (bridge.includesEvidence ? ", verification" : "") +
             (bridge.includesInventory ? ", project counts and coverage" : ""))
        Button("End read session") { bridge.stop() }
      } else {
        Text("Only workflow type and busy flags can be requested by default.")
        Toggle("Also allow verification summary requests", isOn: $shareEvidence)
        Toggle("Also allow project counts, incident count and Code / Runtime coverage", isOn: $shareCounts)
        Button("Open 10-minute request window") {
          bridge.start(workspace: workspace, clone: clone, evidence: shareEvidence, inventory: shareCounts)
          shareCounts = false
          shareEvidence = false
        }
      }
      if !bridge.notice.isEmpty { Text(bridge.notice) }
    }
    .onDisappear { bridge.stop() }
    .onReceive(NotificationCenter.default.publisher(for: NSApplication.willTerminateNotification)) { _ in
      bridge.stop()
    }
  }
}
