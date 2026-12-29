import Foundation
import XCTest
@testable import CSAiEMMacApp

/// String, response and mock-marker checks only. No fixture paths are opened.
final class CodexRelocationTests: XCTestCase {
  func testProtectedRootsRequireKnownEffectiveConfiguration() throws {
    let home = "/fixture/home"
    func roots(_ configuration: CodexStateRoots.Configuration, _ env: String? = nil,
               _ cwd: String? = nil) throws -> [String] {
      try CodexStateRoots.resolve(home: home, configuration: configuration,
                                  sqliteEnvironment: env, launchDirectory: cwd)
    }
    XCTAssertThrowsError(try CodexStateRoots.requireLiveContext())
    XCTAssertThrowsError(try roots(.unavailable))
    XCTAssertThrowsError(try roots(.unavailable, "/fixture/env"))
    XCTAssertEqual(try roots(.resolved("/fixture/config"), "/fixture/env"), [home, "/fixture/config"])
    XCTAssertEqual(try roots(.verifiedAbsent, "/fixture/env"), [home, "/fixture/env"])
    XCTAssertEqual(try roots(.verifiedAbsent), [home])
    XCTAssertEqual(try roots(.verifiedAbsent, "db", "/fixture/start"), [home, "/fixture/start/db"])
    XCTAssertThrowsError(try roots(.verifiedAbsent, "db"))
    XCTAssertThrowsError(try roots(.verifiedAbsent, "../db", "/fixture/start"))
    for bad in ["", "db", "/", "/fixture/../db", "/fixture//db", "/fixture/db\n"] {
      XCTAssertThrowsError(try roots(.resolved(bad), "/fixture/env"))
    }
  }

  func testSeparateStateAliasesAreProtectedInBothDirections() {
    typealias Path = CodexPathSafety.InspectedPath
    let db = Path(physicalPath: "/fixture/state", leafIdentity: "1:2", ancestorIdentities: ["1:1", "1:2"])
    let alias = Path(physicalPath: "/fixture/alias/cache", leafIdentity: "1:3", ancestorIdentities: ["1:2", "1:3"])
    let future = Path(physicalPath: "/fixture/state/proposed", leafIdentity: nil, ancestorIdentities: [])
    let sibling = Path(physicalPath: "/fixture/state-old", leafIdentity: "1:4", ancestorIdentities: ["1:1", "1:4"])
    XCTAssertTrue(db.overlaps(db))
    XCTAssertTrue(db.overlaps(alias))
    XCTAssertTrue(alias.overlaps(db))
    XCTAssertTrue(db.overlaps(future))
    XCTAssertTrue(future.overlaps(db))
    XCTAssertFalse(db.overlaps(sibling))
  }

  func testOneHomeForAllDiscoverySurfaces() throws {
    let fallback = "/fixture/default"
    let home = try XCTUnwrap(CodexDiscoveryHome(
      environment: ["HOME": "/fixture/account", "CODEX_HOME": "~/Moved Home/"], fallback: fallback))
    XCTAssertEqual(home.worktrees, "/fixture/account/Moved Home/worktrees")
    XCTAssertEqual(home.sessions, "/fixture/account/Moved Home/sessions")
    XCTAssertEqual(home.registry, "/fixture/account/Moved Home/.codex-global-state.json")
    XCTAssertEqual(CodexDiscoveryHome(environment: [:], fallback: fallback)?.root, "/fixture/default/.codex")
    XCTAssertEqual(CodexDiscoveryHome(environment: ["CODEX_HOME": "/fixture/custom"],
                                      fallback: fallback)?.root, "/fixture/custom")
    for invalid in ["relative", "~user/data", "/fixture/../unsafe", "/fixture//data", "/", "/bad\nhome"] {
      XCTAssertNil(CodexDiscoveryHome(environment: ["CODEX_HOME": invalid], fallback: fallback))
    }
  }

  func testNegativeRetirementSignals() {
    typealias Marker = CodexPathSafety.Marker
    let standalone: [String: Marker] = [
      "": .directory, "/.git": .directory, "/.git/HEAD": .file, "/.git/objects": .directory,
      "/.git/objects/info": .directory
    ]
    func blocked(_ entries: [String: Marker], git: Bool = true, include: Bool = true, active: Bool = false) -> Bool {
      CodexPathSafety.retirementBlocked(hasGit: git, includeGit: include, active: active) {
        entries[$0] ?? .missing
      }
    }
    XCTAssertFalse(blocked(standalone))
    XCTAssertTrue(blocked(standalone, include: false))
    XCTAssertTrue(blocked(standalone, active: true))
    XCTAssertTrue(blocked(standalone, git: false))
    XCTAssertTrue(blocked(["": .directory]))
    XCTAssertTrue(blocked(["": .directory, "/.git": .file]))
    XCTAssertTrue(blocked(["": .directory, "/.git": .uncertain], git: false))
    for name in ["/.git/worktrees", "/.git/commondir", "/.git/gitdir",
                 "/.git/objects/info/alternates", "/.git/objects/info/http-alternates"] {
      for marker in [Marker.directory, .file, .uncertain] {
        var entries = standalone
        entries[name] = marker
        XCTAssertTrue(blocked(entries))
      }
    }
  }

  func testSafetyFlagsAndStaleSelections() {
    func response(simulated: Bool = true, migration: Bool = false,
                  cleanup: Bool = false, verifiedCount: Int = 3) -> CodexRehearsal.Report {
      .init(simulated: simulated, migrationAllowed: migration, cleanupAllowed: cleanup,
            scope: "both", scenario: "complete", phase: "rehearsed", message: "synthetic",
            plan: nil, entries: 3, staged: 3, checked: verifiedCount, bytes: 130, sessions: 2,
            history: 2, git: "fixture", state: "fixture", readback: "matched",
            sourceCheck: "stable", rollback: "fixture")
    }
    XCTAssertTrue(response().matches(.both, "complete", reviewed: true))
    XCTAssertFalse(response().matches(.both, "complete", reviewed: false))
    XCTAssertFalse(response().matches(.projects, "complete", reviewed: true))
    XCTAssertFalse(response().matches(.both, "stopped", reviewed: true))
    for invalid in [response(simulated: false), response(migration: true), response(cleanup: true),
                    response(verifiedCount: 0), response(verifiedCount: 4)] {
      XCTAssertFalse(invalid.matches(.both, "complete", reviewed: true))
    }
    XCTAssertFalse(CodexRehearsal.valid(String(repeating: "x", count: 64)))
    XCTAssertTrue(CodexRehearsal.valid(String(repeating: "a", count: 64)))
  }
}
