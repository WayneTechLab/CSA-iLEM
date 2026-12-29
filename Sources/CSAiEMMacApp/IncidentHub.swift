import Foundation

enum CSAiEMIncidentSeverity: String, Codable, CaseIterable, Identifiable {
  case recoverable
  case fatal

  var id: String { rawValue }

  var label: String {
    switch self {
    case .recoverable: return "Recoverable"
    case .fatal: return "Fatal blocker"
    }
  }
}

enum CSAiEMIncidentState: String, Codable, CaseIterable, Identifiable {
  case open
  case resolved

  var id: String { rawValue }
}

struct CSAiEMIncident: Identifiable, Codable, Hashable {
  let id: String
  let createdAt: Date
  let kind: String
  let title: String
  let target: String
  let detail: String
  let jobID: String
  let severity: CSAiEMIncidentSeverity
  var evidence: CSAiEMIncidentEvidence
  var state: CSAiEMIncidentState
  var resolution: String?

  init(id: String, createdAt: Date, kind: String, title: String, target: String, detail: String, jobID: String, severity: CSAiEMIncidentSeverity, evidence: CSAiEMIncidentEvidence = .empty, state: CSAiEMIncidentState, resolution: String?) {
    self.id = id
    self.createdAt = createdAt
    self.kind = kind
    self.title = title
    self.target = target
    self.detail = detail
    self.jobID = jobID
    self.severity = severity
    self.evidence = evidence
    self.state = state
    self.resolution = resolution
  }

  enum CodingKeys: String, CodingKey { case id, createdAt, kind, title, target, detail, jobID, severity, evidence, state, resolution }

  init(from decoder: Decoder) throws {
    let values = try decoder.container(keyedBy: CodingKeys.self)
    id = try values.decode(String.self, forKey: .id)
    createdAt = try values.decode(Date.self, forKey: .createdAt)
    kind = try values.decode(String.self, forKey: .kind)
    title = try values.decode(String.self, forKey: .title)
    target = try values.decode(String.self, forKey: .target)
    detail = try values.decode(String.self, forKey: .detail)
    jobID = try values.decode(String.self, forKey: .jobID)
    severity = try values.decode(CSAiEMIncidentSeverity.self, forKey: .severity)
    evidence = try values.decodeIfPresent(CSAiEMIncidentEvidence.self, forKey: .evidence) ?? .empty
    state = try values.decode(CSAiEMIncidentState.self, forKey: .state)
    resolution = try values.decodeIfPresent(String.self, forKey: .resolution)
  }

  var statusLabel: String {
    state == .resolved ? "Resolved" : severity.label
  }
}

struct CSAiEMIncidentEvidence: Codable, Hashable {
  let stage: String
  let source: String?
  let destination: String?
  let receipt: String?
  let checkpoint: String?
  let nextAction: String

  static let empty = CSAiEMIncidentEvidence(stage: "unknown", source: nil, destination: nil, receipt: nil, checkpoint: nil, nextAction: "Review the job detail and choose Retry or Resolve.")

  var summaryLines: [String] {
    ["Stage: \(stage)", source.map { "Source: \($0)" }, destination.map { "Destination: \($0)" }, receipt.map { "Receipt: \($0)" }, checkpoint.map { "Checkpoint: \($0)" }, "Next action: \(nextAction)"].compactMap { $0 }
  }
}

struct CSAiEMIncidentCluster: Identifiable, Hashable {
  let key: String
  let incidentIDs: [String]
  let stage: String
  let target: String
  let openCount: Int
  let fatalCount: Int

  var id: String { key }

  var summary: String {
    "\(incidentIDs.count) incident(s) · \(openCount) open · \(fatalCount) fatal · \(stage)"
  }

  static func group(_ incidents: [CSAiEMIncident]) -> [CSAiEMIncidentCluster] {
    var buckets: [String: [CSAiEMIncident]] = [:]
    for incident in incidents {
      let identity = incident.evidence.source ?? incident.target
      let destination = incident.evidence.destination ?? ""
      let normalized = [incident.kind, incident.evidence.stage, identity, destination]
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
        .joined(separator: "|")
      let key = normalized.isEmpty ? "incident:\(incident.id)" : normalized
      buckets[key, default: []].append(incident)
    }
    return buckets.map { key, values in
      let sorted = values.sorted { $0.createdAt < $1.createdAt }
      let first = sorted.first!
      return CSAiEMIncidentCluster(
        key: key,
        incidentIDs: sorted.map(\.id),
        stage: first.evidence.stage,
        target: first.evidence.source ?? first.target,
        openCount: sorted.filter { $0.state == .open }.count,
        fatalCount: sorted.filter { $0.severity == .fatal }.count
      )
    }.sorted { lhs, rhs in
      if lhs.openCount != rhs.openCount { return lhs.openCount > rhs.openCount }
      return lhs.key < rhs.key
    }
  }
}

enum CSAiEMIncidentClassifier {
  static func evidence(for job: BackgroundJobEntry, severity: CSAiEMIncidentSeverity) -> CSAiEMIncidentEvidence {
    let normalizedKind = job.kind.lowercased()
    let normalizedTitle = job.title.lowercased()
    let stage: String
    if normalizedTitle.contains("stage 3") || normalizedKind.contains("cleanup") {
      stage = "stage-3-cleanup"
    } else if normalizedTitle.contains("stage 2") || normalizedKind.contains("recovery") || normalizedKind.contains("migration") {
      stage = "stage-2-reconciliation"
    } else if normalizedKind.contains("codex") || normalizedKind.contains("index") {
      stage = "stage-1-index"
    } else {
      stage = normalizedKind.isEmpty ? "background-job" : normalizedKind
    }
    let source = value(after: "source", in: job.detail) ?? (stage == "stage-1-index" ? job.target : nil)
    let destination = value(after: "destination", in: job.detail)
    let receipt = value(after: "receipt", in: job.detail)
    let checkpoint = value(after: "checkpoint", in: job.detail)
    let nextAction: String
    if severity == .fatal {
      nextAction = "Resolve the identity, authorization, integrity, or destination blocker before retrying."
    } else if checkpoint != nil {
      nextAction = "Resume from the recorded checkpoint or retry only the affected job."
    } else {
      nextAction = "Retry the affected job; unrelated work can continue."
    }
    return CSAiEMIncidentEvidence(stage: stage, source: source, destination: destination, receipt: receipt, checkpoint: checkpoint, nextAction: nextAction)
  }

  static func severity(for detail: String) -> CSAiEMIncidentSeverity {
    let normalized = detail.lowercased()
    let fatalMarkers = [
      "fatal", "authorization", "identity", "integrity", "protected checkout",
      "destination conflict", "deletion safety", "unsafe destination", "permission denied"
    ]
    return fatalMarkers.contains(where: normalized.contains) ? .fatal : .recoverable
  }

  // Only app-owned text and typed classifications may leave the incident view.
  // Even titles, job IDs, checkpoints and saved guidance can contain private text.
  static func issueTitle(for incident: CSAiEMIncident) -> String {
    let area: String
    switch incident.evidence.stage {
    case "stage-1-index": area = "Index"
    case "stage-2-reconciliation": area = "Reconciliation"
    case "stage-3-cleanup": area = "Cleanup"
    default: area = "Workspace"
    }
    return "[CSA-iEM] \(area) · \(incident.severity.label)"
  }

  static func redactedIssueDraft(for incident: CSAiEMIncident) -> String {
    let guidance = incident.severity == .fatal
      ? "Review the local blocker and preserve both endpoints before considering another attempt."
      : "Review the original job and confirm its current state in the app."
    return """
    ## \(issueTitle(for: incident))

    The incident is \(incident.state == .resolved ? "resolved" : "open").
    \(guidance)

    ### Local evidence
    [REDACTED] Job details, identifiers, storage paths, logs and resolution notes stay in the app.

    ### Reproduction
    Add steps using disposable data and review this draft before sharing it.
    """
  }

  static func matchedJob(for incident: CSAiEMIncident, in jobs: [BackgroundJobEntry]) -> BackgroundJobEntry? {
    let matches = jobs.filter { $0.id == incident.jobID }
    guard incident.state == .open, !incident.jobID.isEmpty, matches.count == 1,
          let job = matches.first, job.kind == incident.kind, job.title == incident.title,
          job.target == incident.target, job.detail == incident.detail, job.finishedAt != nil,
          job.state == .failed || job.state == .cleanupIncomplete || job.state == .cancelled else {
      return nil
    }
    return job
  }

  private static func value(after label: String, in detail: String) -> String? {
    let pattern = "(?i)\\b" + NSRegularExpression.escapedPattern(for: label) + "\\s*[:=]\\s*([^\\n,;]+)"
    guard let expression = try? NSRegularExpression(pattern: pattern),
          let match = expression.firstMatch(in: detail, range: NSRange(detail.startIndex..., in: detail)),
          let range = Range(match.range(at: 1), in: detail) else { return nil }
    let value = String(detail[range]).trimmingCharacters(in: .whitespacesAndNewlines)
    return value.isEmpty ? nil : value
  }
}

enum CSAiEMIncidentStore {
  static func load(from path: String) -> [CSAiEMIncident] {
    guard let data = try? Data(contentsOf: URL(fileURLWithPath: path)) else { return [] }
    return (try? JSONDecoder().decode([CSAiEMIncident].self, from: data)) ?? []
  }

  static func save(_ incidents: [CSAiEMIncident], to path: String) {
    let url = URL(fileURLWithPath: path)
    try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
    guard let data = try? JSONEncoder().encode(incidents) else { return }
    try? data.write(to: url, options: .atomic)
  }
}
