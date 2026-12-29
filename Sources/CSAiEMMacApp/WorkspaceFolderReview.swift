import Darwin
import Foundation
import SwiftUI

/// One requested folder at a time. Never read file contents or follow a link.
enum WorkspaceListing {
  struct Row: Identifiable, Equatable, Sendable {
    let name: String
    let kind: String
    let bytes: Int64?
    let identity: String
    var id: [UInt8] { Array(name.utf8) }
    var selectable: Bool { kind == "Folder" }
  }

  struct Snapshot: Sendable {
    let route: [Row]
    let items: [Row]
    static let pageSize = 20

    func filtered(_ query: String) -> [Row] {
      query.isEmpty ? items : items.filter { $0.name.localizedCaseInsensitiveContains(query) }
    }
  }

  enum Failure: String, LocalizedError {
    case unavailable = "This folder is missing or its storage is unavailable."
    case denied = "This folder cannot be read with current permissions."
    case changed = "The folder changed. Start again from the workspace root."
    case unsupported = "Choose a real workspace folder without links, nested mounts or placeholders."
    case incomplete = "The listing is incomplete. Narrow the folder or refresh when storage is available."
    var errorDescription: String? { rawValue }
    static func current(_ code: Int32) -> Self {
      switch code {
      case ENOENT, ENXIO, ESTALE, ENODEV: return .unavailable
      case EACCES, EPERM: return .denied
      case ENOTDIR, ELOOP: return .unsupported
      default: return .incomplete
      }
    }
  }

  private static func key(_ item: stat) -> String { "\(item.st_dev)-\(item.st_ino)" }

  static func read(root: String, route: [Row]) throws -> Snapshot {
    let parts = root.split(separator: "/").map(String.init)
    guard root.hasPrefix("/"), !parts.isEmpty, parts != ["Volumes"], route.count <= 65,
          (route.isEmpty || route.first?.name == root), !root.utf8.contains(0) else { throw Failure.unsupported }
    var fd = open("/", O_RDONLY | O_DIRECTORY | O_CLOEXEC)
    guard fd >= 0 else { throw Failure.current(errno) }
    defer { close(fd) }
    var start = stat()
    var rootRow: Row?
    let components = parts + route.dropFirst().map(\.name)
    for (i, part) in components.enumerated() {
      try Task.checkCancellation()
      guard part != ".", part != "..", !part.contains("/"), !part.utf8.contains(0) else { throw Failure.unsupported }
      var entry = stat()
      guard fstatat(fd, part, &entry, AT_SYMLINK_NOFOLLOW) == 0 else { throw Failure.current(errno) }
      if i == 1 && parts.first == "Volumes" && entry.st_dev == start.st_dev { throw Failure.unavailable }
      guard entry.st_mode & S_IFMT == S_IFDIR, !LocalSourceResidualScanner.isDatalessFile(flags: entry.st_flags),
            i < parts.count || entry.st_dev == start.st_dev else { throw Failure.unsupported }
      let step = i + 1 - parts.count
      if step >= 0 && !route.isEmpty {
        guard route[step].selectable, route[step].identity == key(entry) else { throw Failure.changed }
      }
      let child = openat(fd, part, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
      guard child >= 0 else { throw Failure.current(errno) }
      close(fd)
      fd = child
      guard fstat(fd, &start) == 0, key(start) == key(entry) else { throw Failure.changed }
      if step == 0 { rootRow = Row(name: root, kind: "Folder", bytes: nil, identity: key(start)) }
    }
    guard let rootRow else { throw Failure.unsupported }
    let copy = dup(fd)
    guard copy >= 0 else { throw Failure.current(errno) }
    guard let stream = fdopendir(copy) else {
      let failure = Failure.current(errno)
      close(copy)
      throw failure
    }
    defer { closedir(stream) }
    var rows = [Row]()
    while true {
      try Task.checkCancellation()
      errno = 0
      guard let entry = readdir(stream) else {
        if errno != 0 { throw Failure.current(errno) }
        break
      }
      let name = withUnsafePointer(to: &entry.pointee.d_name) { p in
        p.withMemoryRebound(to: CChar.self, capacity: Int(MAXNAMLEN) + 1) { String(validatingCString: $0) }
      }
      guard let name else { throw Failure.incomplete }
      if name == "." || name == ".." { continue }
      guard rows.count < 10000 else { throw Failure.incomplete }
      var info = stat()
      guard fstatat(fd, name, &info, AT_SYMLINK_NOFOLLOW) == 0 else { throw Failure.changed }
      let kind: String
      if info.st_dev != start.st_dev { kind = "Nested mount" }
      else if LocalSourceResidualScanner.isDatalessFile(flags: info.st_flags) { kind = "Placeholder" }
      else {
        switch info.st_mode & S_IFMT {
        case S_IFDIR: kind = "Folder"
        case S_IFREG: kind = "File"
        case S_IFLNK: kind = "Link"
        default: kind = "Special"
        }
      }
      rows.append(Row(name: name, kind: kind, bytes: kind == "File" ? info.st_size : nil, identity: key(info)))
    }
    var end = stat()
    guard fstat(fd, &end) == 0, key(start) == key(end),
          start.st_mtimespec.tv_sec == end.st_mtimespec.tv_sec,
          start.st_mtimespec.tv_nsec == end.st_mtimespec.tv_nsec else { throw Failure.changed }
    rows.sort { a, b in a.selectable == b.selectable
      ? a.name.localizedStandardCompare(b.name) == .orderedAscending : a.selectable }
    return Snapshot(route: route.isEmpty ? [rootRow] : route, items: rows)
  }
}

@MainActor
struct WorkspaceFolderReview: View {
  let roots: [String]
  @State private var root = 0
  @State private var route: [WorkspaceListing.Row] = []
  @State private var snapshot: WorkspaceListing.Snapshot?
  @State private var query = ""
  @State private var page = 0
  @State private var status = "Select a workspace root and load its contents."
  @State private var request = UUID()
  @State private var reader: Task<WorkspaceListing.Snapshot, Error>?
  @State private var timeout: Task<Void, Never>?

  private func reset() {
    request = UUID()
    reader?.cancel()
    reader = nil
    timeout?.cancel()
    timeout = nil
    snapshot = nil
    query = ""
    page = 0
  }

  private func load(_ path: [WorkspaceListing.Row]) {
    reset()
    route = path
    let token = request, base = roots[root]
    status = "Reading folder metadata…"
    let task = Task.detached(priority: .userInitiated) { try WorkspaceListing.read(root: base, route: path) }
    reader = task
    timeout = Task {
      do { try await Task.sleep(for: .seconds(10)) } catch { return }
      guard request == token, reader != nil else { return }
      reset()
      status = "Read timed out. The previous result is hidden. Refresh to try again."
    }
    Task {
      let outcome = await task.result
      guard request == token else { return }
      timeout?.cancel()
      reader = nil
      switch outcome {
      case .success(let value):
        route = value.route
        snapshot = value
        status = value.items.isEmpty ? "Folder is empty." : "\(value.items.count) items"
      case .failure(let error): status = error.localizedDescription
      }
    }
  }

  var body: some View {
    PanelCard(title: "Browse workspace", subtitle: "Read one folder on request, including hidden entries. Links and nested mounts stay closed.") {
      Picker("Root", selection: $root) {
        Text("Code").tag(0)
        Text("Import").tag(1)
        Text("Runtime").tag(2)
      }
      .pickerStyle(.segmented)
      .onChange(of: root) { _ in
        reset()
        route = []
        status = "Load this root to see its contents."
      }
      Text(([roots[root]] + route.dropFirst().map(\.name)).joined(separator: "/"))
        .font(.system(.caption, design: .monospaced)).textSelection(.enabled)
      HStack {
        Button("Load root") { load([]) }
        Button("Parent") { load(Array(route.dropLast())) }.disabled(route.count < 2)
        Button("Refresh") { load(route) }.keyboardShortcut(.init("\u{F708}"), modifiers: [])
        if reader != nil {
          Button("Cancel") {
            reset()
            status = "Read cancelled."
          }
        }
        Text(status).font(.caption)
      }
      if let snapshot {
        TextField("Filter names in this folder", text: $query).textFieldStyle(.roundedBorder)
          .onChange(of: query) { _ in page = 0 }
        let rows = snapshot.filtered(query)
        let size = WorkspaceListing.Snapshot.pageSize
        if rows.isEmpty && !query.isEmpty { Text("No names match this filter.") }
        ForEach(Array(rows.dropFirst(page * size).prefix(size))) { item in
          HStack {
            if item.selectable {
              Button(item.name) { load(snapshot.route + [item]) }
            } else {
              Text(item.name).textSelection(.enabled)
            }
            Spacer()
            Text(item.kind)
            if let bytes = item.bytes { Text("\(bytes) bytes").monospacedDigit() }
          }.lineLimit(1)
        }
        if rows.count > size {
          HStack {
            Button("Previous") { page -= 1 }.disabled(page == 0)
            Text("Page \(page + 1) of \((rows.count + size - 1) / size)")
            Button("Next") { page += 1 }.disabled((page + 1) * size >= rows.count)
          }
        }
      }
    }
    .buttonStyle(.bordered)
    .onDisappear { reset() }
  }
}
