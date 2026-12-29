import AppKit
import Combine
import SwiftUI

/// Only file and offline image workflows can submit a plan. The physical review has
/// neither an erase control nor a route from a connector call to execution.
@MainActor
final class DriveCloneModel: ObservableObject {
  enum Mode: String { case files, image, apfs, simulation }
  enum ImageScope: String { case disk, volume, partition }

  struct Report: Decodable {
    var phase: String
    var simulated: Bool?
    var message: String?
    var plan: String?
    var confirmation: String?
    var source: String?
    var target: String?
    var sourceStore: String?
    var targetStore: String?
    var sourceDisk: String?
    var targetDisk: String?
    var sourceBus: String?
    var targetBus: String?
    var layout: String?
    var signature: String?
    var slot: Int?
    var sector: Int?
    var offset: Int64?
    var processedBytes: Int64?
    var inputBytes: Int64?
    var files: Int?
    var folders: Int?
    var links: Int?
    var dependencies: Int?
    var scanned: Int?
    var scannedBytes: Int64?
    var bytes: Int64?
    var free: Int64?
    var excluded: [String]?
    var copied: Int?
    var checked: Int?
    var verifiedFiles: Int?
    var integrity: String?
    var digestMatched: Bool?
    var sourceStable: Bool?
    var compareExit: Int?
    var copyExit: Int?
    var failedAt: String?
    var output: String?
    var contentSHA256: String?

    func incomplete(_ reason: String) -> Report {
      var last = self
      last.failedAt = failedAt ?? phase
      last.phase = integrity == "failed" ? "filesystem-failed" : "unverified"
      last.message = reason + " Counts are the last reported values. Preserve originals and partial copies."
      last.plan = nil
      last.confirmation = nil
      last.contentSHA256 = nil
      last.verifiedFiles = 0
      return last
    }
  }

  @Published var mode = Mode.files {
    didSet {
      source = ""
      target = ""
      offline = false
      invalidate()
    }
  }
  @Published var imageScope = ImageScope.disk { didSet { invalidate() } }
  @Published var slot = "1" { didSet { invalidate() } }
  @Published var sector = 512 { didSet { invalidate() } }
  @Published var offline = false { didSet { invalidate() } }
  @Published var scenario = "normal" { didSet { invalidate() } }
  @Published private(set) var source = ""
  @Published private(set) var target = ""
  @Published private(set) var result: Report?
  @Published private(set) var running = false
  @Published private(set) var stopping = false
  @Published var typed = ""

  private var helper: Process?
  private var request: Pipe?
  private var latestLine = ""
  var hasReceipt: Bool { !running && !latestLine.isEmpty }

  var ready: Bool {
    if mode == .simulation { return !running }
    guard !running, !source.isEmpty, !target.isEmpty else { return false }
    if mode != .image { return true }
    guard offline else { return false }
    if imageScope != .partition { return true }
    guard let number = Int(slot), String(number) == slot else { return false }
    return (1...32768).contains(number)
  }

  var canStart: Bool {
    (mode == .files || mode == .image) && ready && result?.phase == "review" &&
      result?.plan != nil && typed.hasPrefix("COPY ") && typed == result?.confirmation
  }

  private func invalidate() {
    typed = ""
    latestLine = ""
    result = nil
  }

  func select(source selectingSource: Bool) {
    guard !running else { return }
    let panel = NSOpenPanel()
    let workflow = mode
    let image = selectingSource && workflow == .image
    panel.title = image ? "Select an offline .img or .raw file" :
      (selectingSource ? "Select the original" : "Select an empty destination on another drive")
    panel.canChooseDirectories = !image
    panel.canChooseFiles = image
    panel.canCreateDirectories = false
    panel.allowsMultipleSelection = false
    panel.resolvesAliases = false
    panel.begin { [weak self] choice in
      guard let self, !self.running, self.mode == workflow, choice == .OK, let path = panel.url?.path else { return }
      self.invalidate()
      self.offline = false
      if selectingSource { self.source = path } else { self.target = path }
    }
  }

  func stop() {
    guard running, !stopping else { return }
    stopping = true
    if let helper, helper.isRunning { helper.interrupt() }
  }

  func copyReceipt() {
    guard !running, !latestLine.isEmpty else { return }
    NSPasteboard.general.clearContents()
    NSPasteboard.general.setString(latestLine, forType: .string)
  }

  private func fail(_ reason: String) {
    latestLine = ""
    result = (result ?? Report(phase: "startup")).incomplete(reason)
  }

  static var helperDirectory: URL {
    if Bundle.main.bundleURL.pathExtension == "app", let resources = Bundle.main.resourceURL {
      return resources.appendingPathComponent("CLI")
    }
    return URL(fileURLWithPath: #filePath).deletingLastPathComponent()
      .deletingLastPathComponent().deletingLastPathComponent()
  }

  func run(approvedPlan: String? = nil) {
    guard ready else { return }
    var fields = ["mode": mode.rawValue, "source": source, "target": target]
    if mode == .simulation { fields = ["mode": mode.rawValue, "scenario": scenario] }
    if mode == .image {
      fields["scope"] = imageScope.rawValue
      fields["slot"] = imageScope == .partition ? slot : "0"
      fields["sector"] = String(sector)
      fields["offline"] = offline ? "yes" : "no"
    }
    if let plan = approvedPlan {
      guard canStart, result?.plan == plan else { return }
      fields["plan"] = plan
      fields["confirmation"] = typed
    }
    invalidate()
    let script = Self.helperDirectory.appendingPathComponent("csa_clone.py")
    let child = Process()
    let input = Pipe(), output = Pipe()
    child.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    child.arguments = ["-I", "-S", "-B", script.path, "--native"]
    child.environment = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"]
    child.currentDirectoryURL = URL(fileURLWithPath: "/")
    child.standardInput = input
    child.standardOutput = output
    child.standardError = FileHandle.nullDevice
    do {
      var data = try JSONEncoder().encode(fields)
      data.append(10)
      guard data.count < 65536, FileManager.default.isReadableFile(atPath: script.path) else {
        fail("The bundled helper or request is unavailable.")
        return
      }
      try child.run()
      try input.fileHandleForWriting.write(contentsOf: data)
      try input.fileHandleForWriting.close()
    } catch {
      if child.isRunning { child.interrupt() }
      fail("Cannot open the bundled clone helper. Check Python 3 and app packaging.")
      return
    }
    helper = child
    request = input
    running = true
    stopping = false
    Task {
      defer {
        helper = nil
        request = nil
        running = false
        stopping = false
      }
      do {
        for try await line in output.fileHandleForReading.bytes.lines {
          let report = try JSONDecoder().decode(Report.self, from: Data(line.utf8))
          latestLine = line
          result = report
        }
      } catch {
        stop()
        try? output.fileHandleForReading.close()
        fail("Helper response interrupted or unreadable.")
      }
      let code = await Task.detached {
        child.waitUntilExit()
        return child.terminationStatus
      }.value
      let terminal = ["review", "blocked", "stopped", "unverified", "copy-incomplete",
                      "comparison-failed", "filesystem-failed", "selected-content-matched",
                      "content-matched-review-links", "volume-content-matched", "image-bytes-matched"]
      if code != 0 || !terminal.contains(result?.phase ?? "") {
        fail("Helper exited without a complete result. The cause is unknown.")
      }
    }
  }
}

struct DriveClonePanel: View {
  @ObservedObject var model: DriveCloneModel
  let otherOperation: Bool

  private func choice(_ source: Bool) -> some View {
    HStack {
      Button(source ? "Choose source…" : "Choose empty destination…") {
        model.select(source: source)
      }
      .disabled(model.running)
      Text((source ? model.source : model.target).isEmpty ? "No folder selected" :
             (source ? model.source : model.target))
        .font(.system(.body, design: .monospaced))
        .textSelection(.enabled)
        .fixedSize(horizontal: false, vertical: true)
    }
  }

  private func bytes(_ value: Int64?) -> String {
    guard let value else { return "Pending" }
    return ByteCountFormatter.string(fromByteCount: value, countStyle: .file)
  }

  @ViewBuilder private func review(_ report: DriveCloneModel.Report) -> some View {
    let physical = model.mode == .apfs
    PanelCard(title: physical ? "Eligibility review only" : "Check both identities",
              subtitle: physical ? "Physical APFS replication unavailable. No data was transferred." :
                "A new folder is created only after the plan, selection and source have been checked again.") {
      Text("Source   \(report.sourceBus ?? "Unknown")  ·  \(report.sourceDisk ?? "")  ·  \(report.source ?? "")")
      Text("Source store   \(report.sourceStore ?? "")")
      Text("Target   \(report.targetBus ?? "Unknown")  ·  \(report.targetDisk ?? "")  ·  \(report.target ?? "")")
      Text("Target store   \(report.targetStore ?? "")")
      if model.mode == .image {
        Text("\(report.layout ?? "Unknown")  ·  \(report.signature ?? "Unknown")  ·  \(report.sector ?? 0)-byte logical sectors")
        if let slot = report.slot, slot > 0 { Text("Partition \(slot)  ·  starts at byte \(report.offset ?? 0)") }
        Text("\(report.bytes ?? 0) of \(report.inputBytes ?? 0) bytes  ·  \(bytes(report.free)) free")
        Text("New file  ·  \(report.output ?? "")").textSelection(.enabled)
      } else {
        Text("\(report.files ?? 0) files  ·  \(report.folders ?? 0) folders  ·  \(report.links ?? 0) links  ·  \(bytes(report.bytes)) required  ·  \(bytes(report.free)) free")
      }
      if let excluded = report.excluded, !excluded.isEmpty {
        Text("Excluded volume housekeeping  ·  " + excluded.joined(separator: ", "))
      }
      if (report.dependencies ?? 0) > 0 {
        Label("\(report.dependencies ?? 0) Git or link dependencies need review. A copy may still depend on its source.",
              systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
      }
      if !physical, let phrase = report.confirmation, let plan = report.plan {
        Text("Type the exact confirmation below to authorize the file copy.")
        Text(phrase).font(.system(.body, design: .monospaced)).textSelection(.enabled)
        TextField("File copy confirmation", text: $model.typed).textFieldStyle(.roundedBorder)
        Button(model.mode == .image ? "Copy and verify image" : "Start file clone") {
          model.run(approvedPlan: plan)
        }
          .disabled(!model.canStart || otherOperation)
      }
    }
  }

  private func status(_ report: DriveCloneModel.Report) -> some View {
    PanelCard(title: report.phase.replacingOccurrences(of: "-", with: " ").capitalized,
              subtitle: report.message ?? "Keep both drives connected until the worker stops.") {
      if let stage = report.failedAt { Text("Last phase  ·  \(stage)") }
      if let name = report.output {
        Text("Destination item  ·  \(name)").textSelection(.enabled)
      }
      if model.mode == .image {
        Text("Current pass  ·  \(bytes(report.processedBytes)) of \(bytes(report.bytes))")
        Text("Only the selected byte range is checked. A partial image may be unusable.")
      } else if report.phase == "preflight" {
        Text("Inventory  ·  \(report.scanned ?? 0) files  ·  \(bytes(report.scannedBytes)) read")
      }
      Text("File copy  ·  \(report.copied ?? 0) of \(report.files.map { String($0) } ?? "unknown")  ·  \(report.copyExit == 0 ? "finished" : "not confirmed")")
      Text("Destination readback  ·  \(report.checked ?? 0) files read  ·  \(report.digestMatched == true ? "digest matched" : "no confirmed match")")
      Text("Verified file contents  ·  \(report.verifiedFiles ?? 0) files")
      Text("Source recheck  ·  \(report.sourceStable == true ? "stable" : "unverified")")
      Text("Filesystem integrity  ·  \(report.integrity ?? "unchecked")")
      if model.mode != .image {
        Text("Git independence  ·  unverified   /   \(report.dependencies ?? 0) flagged dependencies")
      }
      if let sha = report.contentSHA256 {
        Text(sha).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
      }
      if model.hasReceipt, report.phase != "blocked" {
        Button("Copy result as JSON") { model.copyReceipt() }
        Text("The clipboard receipt includes storage identifiers. Keep it private.").font(.caption)
      }
    }
  }

  private var simulationOptions: some View {
    VStack(alignment: .leading, spacing: 10) {
      Text("In-memory examples only. No mounted media or project files are consulted. Simulated outcomes are excluded from the Codex evidence summary.")
      Picker("Scenario", selection: $model.scenario) {
        Group {
          Text("Whole image · NVMe to USB").tag("normal")
          Text("4K sectors · SD to SATA").tag("sector")
          Text("Same physical device").tag("alias")
          Text("Insufficient space").tag("capacity")
          Text("Destination disappears").tag("lost")
          Text("Operator stop").tag("stop")
          Text("Exit 23 and stale comparison").tag("stale")
          Text("APFS integrity failure").tag("integrity")
          Text("Dependent Git worktree").tag("dependent")
          Text("Readback mismatch").tag("mismatch")
        }
      }.disabled(model.running)
      Button("Run simulation") { model.run() }.disabled(!model.ready || otherOperation)
    }
  }

  private var imageOptions: some View {
    VStack(alignment: .leading, spacing: 10) {
      Text("Choose a raw .img or .raw file on an external APFS drive. The output is a new file on another external APFS drive. Never select a device or a mounted image.")
      Picker("Image scope", selection: $model.imageScope) {
        Text("Full disk image").tag(DriveCloneModel.ImageScope.disk)
        Text("Volume image").tag(DriveCloneModel.ImageScope.volume)
        Text("One partition").tag(DriveCloneModel.ImageScope.partition)
      }
      Picker("Logical sector bytes", selection: $model.sector) {
        Text("512").tag(512)
        Text("4096").tag(4096)
      }
      if model.imageScope == .partition {
        TextField("MBR primary or GPT slot, starting at 1", text: $model.slot).textFieldStyle(.roundedBorder)
        Text("Copies only the selected partition. Both GPT headers and arrays must agree.")
      } else {
        Text("All bytes in the input are included, even unused space and deleted or private data.")
      }
      Text("Format signatures are hints. A matching hash cannot certify filesystem health, decryption or bootability.")
    }.disabled(model.running)
  }

  var body: some View {
    VStack(alignment: .leading, spacing: 18) {
      PanelCard(title: "Drive cloning", subtitle: "Keep originals and partial copies. No automatic cleanup or restart.") {
        Label("Physical APFS replication unavailable", systemImage: "lock.fill")
          .font(.headline).foregroundStyle(.orange)
        Text("External APFS data-volume replication is limited to eligibility review. No partition map, other volumes or bootable clone. This version cannot submit a replication job.")
        Picker("Workflow", selection: $model.mode) {
          Text("File clone").tag(DriveCloneModel.Mode.files)
          Text("Offline image").tag(DriveCloneModel.Mode.image)
          Text("APFS eligibility only").tag(DriveCloneModel.Mode.apfs)
          Text("Simulator").tag(DriveCloneModel.Mode.simulation)
        }.pickerStyle(.segmented).disabled(model.running)
        if model.mode == .simulation {
          simulationOptions
        } else {
          selectionOptions
        }
      }
      if let result = model.result {
        if model.mode == .simulation {
          Label("Simulation only · \(result.sourceBus ?? "Unknown") to \(result.targetBus ?? "Unknown")", systemImage: "testtube.2")
            .font(.headline).foregroundStyle(.orange)
        }
        if result.phase == "review" { review(result) } else { status(result) }
      }
    }
    .buttonStyle(.bordered)
    .foregroundStyle(.white)
  }

  @ViewBuilder private var selectionOptions: some View {
    if model.mode == .files {
      Text("Copy the selected files to a new folder on a different external APFS drive. Choose an empty destination. Use a fresh drive if previous media is suspect.")
      Text("Checks file bytes, directory structure, link targets, file modes, modification times and extended attributes. OS housekeeping at volume roots is excluded. Ownership, ACLs, hard-link topology and bootability are outside the check.")
    } else if model.mode == .image {
      imageOptions
    } else {
      Text("Select two external, standalone APFS volume roots. Review requires a read-only source and a dedicated, empty target with no snapshots. No replication can start here.")
    }
    Text("Internal, startup, virtual, multi-store, grouped, non-APFS and unknown devices are unsupported.")
    choice(true)
    choice(false)
    if model.mode == .image {
      Toggle("I confirmed the input is a raw, unmounted image and no other process is changing it.",
             isOn: $model.offline)
        .disabled(model.running || model.source.isEmpty || model.target.isEmpty)
    }
    if otherOperation { Text("Wait for the existing workspace operation to finish.").foregroundStyle(.orange) }
    HStack {
      Button(model.mode == .apfs ? "Check eligibility only" : "Review copy") {
        model.run()
      }.disabled(otherOperation || !model.ready)
      if model.running {
        ProgressView().controlSize(.small)
        Button(model.stopping ? "Stopping…" : "Stop and preserve partial") { model.stop() }
          .disabled(model.stopping)
      }
    }
  }
}
