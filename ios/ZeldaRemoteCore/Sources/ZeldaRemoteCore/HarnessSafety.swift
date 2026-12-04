import Foundation

/// Session permission mode reported by `z3cli --serve` (`/permission-mode`).
public enum ZRPermissionMode: String, Sendable, Equatable, CaseIterable, Identifiable {
    case manual
    case acceptEdits = "accept-edits"
    case plan

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .manual: return "Ask"
        case .acceptEdits: return "Accept Edits"
        case .plan: return "Plan"
        }
    }

    public var detail: String {
        switch self {
        case .manual: return "Every tool call asks before it runs."
        case .acceptEdits: return "Workspace file edits run without asking. Each is checkpointed for rewind."
        case .plan: return "Writes are blocked. The model answers with a plan."
        }
    }

    public var symbol: String {
        switch self {
        case .manual: return "hand.raised"
        case .acceptEdits: return "pencil.and.list.clipboard"
        case .plan: return "list.bullet.rectangle"
        }
    }
}

/// A rewindable set of file changes produced by one chat request.
public struct ZRCheckpoint: Equatable, Sendable, Identifiable {
    public var id: String { checkpointId }
    public let checkpointId: String
    public let label: String
    public let createdAt: Date
    public let paths: [String]
    public let rewound: Bool

    public init(checkpointId: String, label: String, createdAt: Date, paths: [String], rewound: Bool) {
        self.checkpointId = checkpointId
        self.label = label
        self.createdAt = createdAt
        self.paths = paths
        self.rewound = rewound
    }

    public var fileCountLabel: String {
        "\(paths.count) file\(paths.count == 1 ? "" : "s")"
    }

    public static func from(dictionary d: [String: Any]) -> ZRCheckpoint? {
        guard let id = d["checkpoint_id"] as? String, !id.isEmpty else { return nil }
        let created = (d["created_at"] as? Double)
            ?? (d["created_at"] as? NSNumber)?.doubleValue
            ?? Date().timeIntervalSince1970
        return ZRCheckpoint(
            checkpointId: id,
            label: (d["label"] as? String) ?? "edit",
            createdAt: Date(timeIntervalSince1970: created),
            paths: (d["paths"] as? [String]) ?? [],
            rewound: (d["rewound"] as? Bool) ?? false
        )
    }
}

/// Token and cost meter from the backend's `usage` payload.
public struct ZRUsageSnapshot: Equatable, Sendable {
    public enum BudgetLevel: String, Sendable, Equatable {
        case off
        case ok
        case warn
        case over
    }

    public let promptTokens: Int
    public let completionTokens: Int
    public let totalTokens: Int
    public let estimatedCostUSD: Double
    public let unpricedTokens: Int
    public let budgetTokens: Int
    public let budgetFraction: Double
    public let budgetLevel: BudgetLevel

    public static let empty = ZRUsageSnapshot(
        promptTokens: 0,
        completionTokens: 0,
        totalTokens: 0,
        estimatedCostUSD: 0,
        unpricedTokens: 0,
        budgetTokens: 0,
        budgetFraction: 0,
        budgetLevel: .off
    )

    public init(
        promptTokens: Int,
        completionTokens: Int,
        totalTokens: Int,
        estimatedCostUSD: Double,
        unpricedTokens: Int,
        budgetTokens: Int,
        budgetFraction: Double,
        budgetLevel: BudgetLevel
    ) {
        self.promptTokens = promptTokens
        self.completionTokens = completionTokens
        self.totalTokens = totalTokens
        self.estimatedCostUSD = estimatedCostUSD
        self.unpricedTokens = unpricedTokens
        self.budgetTokens = budgetTokens
        self.budgetFraction = budgetFraction
        self.budgetLevel = budgetLevel
    }

    public static func from(dictionary d: [String: Any]) -> ZRUsageSnapshot {
        let budget = (d["budget"] as? [String: Any]) ?? [:]
        let level = BudgetLevel(rawValue: (budget["level"] as? String) ?? "off") ?? .off
        return ZRUsageSnapshot(
            promptTokens: ParsedRPC.intValue(d["prompt_tokens"]) ?? 0,
            completionTokens: ParsedRPC.intValue(d["completion_tokens"]) ?? 0,
            totalTokens: ParsedRPC.intValue(d["total_tokens"]) ?? 0,
            estimatedCostUSD: doubleValue(d["estimated_cost_usd"]) ?? 0,
            unpricedTokens: ParsedRPC.intValue(d["unpriced_tokens"]) ?? 0,
            budgetTokens: ParsedRPC.intValue(budget["budget_tokens"]) ?? 0,
            budgetFraction: doubleValue(budget["fraction"]) ?? 0,
            budgetLevel: level
        )
    }

    /// Compact label such as `12.4k / 200k tokens` or `12.4k tokens`.
    public var tokenLabel: String {
        if budgetTokens > 0 {
            return "\(Self.compact(totalTokens)) / \(Self.compact(budgetTokens))"
        }
        return "\(Self.compact(totalTokens)) tokens"
    }

    public var costLabel: String? {
        guard estimatedCostUSD > 0 else { return nil }
        return String(format: "$%.2f", estimatedCostUSD)
    }

    public static func compact(_ value: Int) -> String {
        switch value {
        case 1_000_000...: return String(format: "%.1fM", Double(value) / 1_000_000)
        case 1_000...: return String(format: "%.1fk", Double(value) / 1_000)
        default: return "\(value)"
        }
    }

    private static func doubleValue(_ any: Any?) -> Double? {
        switch any {
        case let d as Double: return d
        case let n as NSNumber: return n.doubleValue
        default: return nil
        }
    }
}
