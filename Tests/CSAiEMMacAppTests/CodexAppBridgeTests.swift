import XCTest
@testable import CSAiEMMacApp

final class CodexAppBridgeTests: XCTestCase {
  @MainActor
  func testStaleButtonsCannotAnswerAnotherPrompt() async throws {
    let gate = AppApprovalGate()
    let end = ContinuousClock.now.advanced(by: .seconds(60))
    var decisions: [String] = []
    let record: (AppApprovalGate.Prompt, Bool) -> Void = { prompt, approved in
      decisions.append("\(prompt.serial) \(approved)")
    }
    XCTAssertTrue(gate.present(serial: 1, operation: .status, sessionEnd: end, reply: record))
    let first = try XCTUnwrap(gate.pending)
    // Capture the very same action closures used by the SwiftUI buttons.
    let staleClick = gate.action(for: first, approve: true)
    let staleDenial = gate.action(for: first, approve: false)
    XCTAssertFalse(gate.present(serial: 2, operation: .status, sessionEnd: end, reply: record))
    staleDenial()
    XCTAssertTrue(gate.present(serial: 2, operation: .status, sessionEnd: end, reply: record))
    let second = try XCTUnwrap(gate.pending)
    staleClick()
    staleDenial()
    XCTAssertTrue(gate.pending === second)
    XCTAssertEqual(decisions, ["1 false"])
    let share = gate.action(for: second, approve: true)
    share()
    share()
    XCTAssertEqual(decisions, ["1 false", "2 true"])
    XCTAssertNil(gate.pending)
  }

  @MainActor
  func testRevocationInvalidatesCapturedButtonEvenIfSerialAndOperationRepeat() async throws {
    let gate = AppApprovalGate()
    let end = ContinuousClock.now.advanced(by: .seconds(60))
    var replies = 0
    let record: (AppApprovalGate.Prompt, Bool) -> Void = { _, _ in replies += 1 }
    XCTAssertFalse(gate.present(serial: 1, operation: .inventory, sessionEnd: .now, reply: record))
    XCTAssertTrue(gate.present(serial: 1, operation: .inventory, sessionEnd: end, reply: record))
    let click = gate.action(for: try XCTUnwrap(gate.pending), approve: true)
    gate.invalidate()
    click()
    XCTAssertTrue(gate.present(serial: 1, operation: .inventory, sessionEnd: end, reply: record))
    let replacement = try XCTUnwrap(gate.pending)
    click()
    XCTAssertTrue(gate.pending === replacement)
    XCTAssertEqual(replies, 0)
    gate.invalidate()
  }

  @MainActor
  func testSimulatedReadbackNeverBecomesLiveEvidence() async {
    var report = DriveCloneModel.Report(phase: "selected-content-matched")
    report.simulated = true
    report.verifiedFiles = 1
    let result = AppRead.evidence(report)
    XCTAssertEqual(result["phase"] as? String, "idle")
    XCTAssertEqual(result["verifiedFiles"] as? Int, 0)
  }

  func testOperationScopesAndExactPathCoverage() {
    XCTAssertNil(AppRead.allowed(id: 0, evidence: true, inventory: true, active: true))
    XCTAssertNil(AppRead.allowed(id: 1, evidence: true, inventory: true, active: false))
    XCTAssertNil(AppRead.allowed(id: 2, evidence: false, inventory: true, active: true))
    XCTAssertNil(AppRead.allowed(id: 3, evidence: true, inventory: false, active: true))
    XCTAssertNil(AppRead.allowed(id: 4, evidence: true, inventory: false, active: true))
    XCTAssertEqual(AppRead.allowed(id: 1, evidence: false, inventory: false, active: true), .status)
    let counts = AppRead.coverage(code: ["a", "b"], runtime: ["a", "c"],
                                  codex: ["a", "a", "b", "c", "old-name", ""])
    XCTAssertEqual(counts, ["codexRoots": 4, "matchesCode": 2, "matchesRuntime": 2, "unmatched": 1])
  }

  @MainActor
  func testIncompleteHelperReplyPreservesEvidenceWithoutKeepingApproval() async {
    var report = DriveCloneModel.Report(phase: "compare")
    report.checked = 120
    report.copyExit = 0
    report.confirmation = "stale approval"
    report.plan = "stale plan"
    let stopped = report.incomplete("Connection lost.")
    XCTAssertEqual(stopped.checked, 120)
    XCTAssertEqual(stopped.copyExit, 0)
    XCTAssertEqual(stopped.verifiedFiles, 0)
    XCTAssertEqual(stopped.phase, "unverified")
    XCTAssertNil(stopped.plan)
    XCTAssertNil(stopped.confirmation)
    report.integrity = "failed"
    XCTAssertEqual(report.incomplete("Connection lost.").phase, "filesystem-failed")
  }

  @MainActor
  func testEvidenceLeavesPrivateValuesOut() async throws {
    var report = DriveCloneModel.Report(phase: "filesystem-failed")
    report.target = "private volume"
    report.message = "private error"
    report.confirmation = "private confirmation"
    report.output = "private directory"
    report.contentSHA256 = "private digest"
    report.integrity = "failed"
    report.copyExit = 0
    let result = AppRead.evidence(report)
    let data = try JSONSerialization.data(withJSONObject: result)
    XCTAssertFalse(String(decoding: data, as: UTF8.self).contains("private"))
    XCTAssertEqual(result["integrity"] as? String, "failed")
    XCTAssertEqual(result["copyExit"] as? Int, 0)
    XCTAssertEqual(result["verifiedFiles"] as? Int, 0)
    XCTAssertEqual(result["cleanupAllowed"] as? Bool, false)
  }
}
