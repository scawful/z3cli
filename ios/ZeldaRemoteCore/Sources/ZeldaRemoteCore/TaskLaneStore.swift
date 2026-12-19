import Combine
import Foundation

public enum ZRTaskLaneStatus: String, Codable, CaseIterable, Sendable, Identifiable {
    case queued
    case running
    case needsReview = "needs_review"
    case done
    case blocked

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .queued: return "Queued"
        case .running: return "Running"
        case .needsReview: return "Review"
        case .done: return "Done"
        case .blocked: return "Blocked"
        }
    }
}

public struct ZRTaskLaneItem: Codable, Identifiable, Equatable, Sendable {
    public var id: String
    public var title: String
    public var lane: String
    public var initialPrompt: String
    public var status: ZRTaskLaneStatus
    public var contextFiles: [String]
    public var handoffPath: String
    public var lastHandoff: String
    public var sessionIds: [String]
    public var runCount: Int
    public var updatedAt: Double

    enum CodingKeys: String, CodingKey {
        case id, title, lane, status
        case initialPrompt = "initial_prompt"
        case contextFiles = "context_files"
        case handoffPath = "handoff_path"
        case lastHandoff = "last_handoff"
        case sessionIds = "session_ids"
        case runCount = "run_count"
        case updatedAt = "updated_at"
    }

    public init(
        id: String,
        title: String,
        lane: String,
        initialPrompt: String,
        status: ZRTaskLaneStatus = .queued,
        contextFiles: [String] = [],
        handoffPath: String = "",
        lastHandoff: String = "",
        sessionIds: [String] = [],
        runCount: Int = 0,
        updatedAt: Double = Date().timeIntervalSince1970
    ) {
        self.id = id
        self.title = title
        self.lane = lane
        self.initialPrompt = initialPrompt
        self.status = status
        self.contextFiles = contextFiles
        self.handoffPath = handoffPath
        self.lastHandoff = lastHandoff
        self.sessionIds = sessionIds
        self.runCount = runCount
        self.updatedAt = updatedAt
    }

    public func buildDispatchPrompt(extraNote: String = "") -> String {
        var parts: [String] = [
            "## Tracked Task [\(lane)] · \(title) (`\(id)`)",
            initialPrompt,
        ]
        if !contextFiles.isEmpty {
            let fileLines = contextFiles.map { "- `\($0)`" }.joined(separator: "\n")
            parts.append("### Primary Files (inspect directly with `workspace_read` using `query` or `start_line`)\n\(fileLines)")
        }
        let trimmedLast = lastHandoff.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedLast.isEmpty {
            parts.append("### Previous Run Handoff (continue from here, do not redo finished work)\n\(trimmedLast)")
        } else if !handoffPath.isEmpty {
            let expanded = (handoffPath as NSString).expandingTildeInPath
            if let text = try? String(contentsOfFile: expanded, encoding: .utf8) {
                let cleaned = text.trimmingCharacters(in: .whitespacesAndNewlines)
                if !cleaned.isEmpty {
                    let excerpt = cleaned.count > 2400
                        ? String(cleaned.prefix(2400)) + "\n... [handoff excerpt truncated]"
                        : cleaned
                    parts.append("### Upstream Handoff (`\(handoffPath)`)\n\(excerpt)")
                }
            }
        }
        let trimmedNote = extraNote.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedNote.isEmpty {
            parts.append("### Additional Direction\n\(trimmedNote)")
        }
        parts.append(
            "### Output Contract\n"
                + "End with a concise **Handoff Summary** (3-5 bullets: verified findings with file:line, "
                + "any changes made, and exact next step) so the next run in this lane can pick up cleanly."
        )
        return parts.joined(separator: "\n\n")
    }
}

@MainActor
public final class ZRTaskLaneStore: ObservableObject {
    @Published public private(set) var items: [ZRTaskLaneItem] = []

    public let storageURL: URL

    public init(storageURL: URL? = nil) {
        self.storageURL = storageURL ?? Self.defaultStorageURL()
        reload()
    }

    public static func defaultStorageURL() -> URL {
        if let raw = ProcessInfo.processInfo.environment["Z3CLI_TASK_LANES_PATH"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !raw.isEmpty
        {
            return URL(fileURLWithPath: (raw as NSString).expandingTildeInPath)
        }
        return URL(fileURLWithPath: StudioPaths.homeDirectory)
            .appendingPathComponent(".local/share/z3cli/task_lanes.json")
    }

    public var lanes: [String] {
        Array(Set(items.map(\.lane))).sorted()
    }

    public func reload() {
        guard let data = try? Data(contentsOf: storageURL),
              let decoded = try? JSONDecoder().decode([ZRTaskLaneItem].self, from: data)
        else {
            return
        }
        items = decoded
    }

    public func save() {
        do {
            try FileManager.default.createDirectory(
                at: storageURL.deletingLastPathComponent(),
                withIntermediateDirectories: true
            )
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            let data = try encoder.encode(items)
            try data.write(to: storageURL, options: .atomic)
        } catch {
            // Keep in-memory state if disk write fails.
        }
    }

    public func addTask(
        title: String,
        lane: String,
        initialPrompt: String,
        contextFiles: [String] = [],
        handoffPath: String = ""
    ) {
        let slugBase = title
            .lowercased()
            .replacingOccurrences(of: "[^a-z0-9]+", with: "-", options: .regularExpression)
            .trimmingCharacters(in: CharacterSet(charactersIn: "-"))
        var candidate = String((slugBase.isEmpty ? "task-\(Int(Date().timeIntervalSince1970))" : slugBase).prefix(40))
        var suffix = 2
        while items.contains(where: { $0.id == candidate }) {
            candidate = "\(slugBase.prefix(34))-\(suffix)"
            suffix += 1
        }
        let item = ZRTaskLaneItem(
            id: candidate,
            title: title.trimmingCharacters(in: .whitespacesAndNewlines),
            lane: lane.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "general" : lane.trimmingCharacters(in: .whitespacesAndNewlines),
            initialPrompt: initialPrompt.trimmingCharacters(in: .whitespacesAndNewlines),
            contextFiles: contextFiles.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty },
            handoffPath: handoffPath.trimmingCharacters(in: .whitespacesAndNewlines)
        )
        items.insert(item, at: 0)
        save()
    }

    public func markRunning(id: String, sessionId: String? = nil) {
        guard let idx = items.firstIndex(where: { $0.id == id }) else { return }
        items[idx].status = .running
        items[idx].runCount += 1
        if let sid = sessionId, !sid.isEmpty, !items[idx].sessionIds.contains(sid) {
            items[idx].sessionIds.append(sid)
        }
        items[idx].updatedAt = Date().timeIntervalSince1970
        save()
    }

    public func recordHandoff(
        id: String,
        summary: String,
        status: ZRTaskLaneStatus = .needsReview,
        sessionId: String? = nil
    ) {
        guard let idx = items.firstIndex(where: { $0.id == id }) else { return }
        let trimmed = summary.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty {
            items[idx].lastHandoff = String(trimmed.prefix(3000))
        }
        items[idx].status = status
        if let sid = sessionId, !sid.isEmpty, !items[idx].sessionIds.contains(sid) {
            items[idx].sessionIds.append(sid)
        }
        items[idx].updatedAt = Date().timeIntervalSince1970
        save()
    }

    public func setStatus(id: String, status: ZRTaskLaneStatus) {
        guard let idx = items.firstIndex(where: { $0.id == id }) else { return }
        items[idx].status = status
        items[idx].updatedAt = Date().timeIntervalSince1970
        save()
    }
}
