import Foundation

/// Session permission mode reported by `z3cli --serve` (`/permission-mode`).
public enum ZRPermissionMode: String, Sendable, Equatable, CaseIterable, Identifiable {
    case autoRead = "auto-read"
    case manual
    case acceptEdits = "accept-edits"
    case plan
    case bypass

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .autoRead: return "Auto Read"
        case .manual: return "Ask All"
        case .acceptEdits: return "Accept Edits"
        case .plan: return "Plan"
        case .bypass: return "Bypass"
        }
    }

    public var detail: String {
        switch self {
        case .autoRead: return "Read-only tools run silently; writes and shell commands ask inline."
        case .manual: return "Every tool call asks before it runs."
        case .acceptEdits: return "Workspace file edits run without asking. Each is checkpointed for rewind."
        case .plan: return "Writes are blocked. The model answers with a plan."
        case .bypass: return "All tools auto-approve for unattended queued runs (still checkpointed)."
        }
    }

    public var symbol: String {
        switch self {
        case .autoRead: return "eye.fill"
        case .manual: return "hand.raised"
        case .acceptEdits: return "pencil.and.list.clipboard"
        case .plan: return "list.bullet.rectangle"
        case .bypass: return "bolt.shield"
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

// MARK: - Verification (`verification/result`)

/// Before/after comparison for a smoke-test screenshot, from `app/visual_baseline.py`.
public struct ZRVisualDiff: Equatable, Sendable {
    /// One of "match", "changed", "size_changed", "baseline_created", "error".
    public let status: String
    public let changedPixels: Int
    public let totalPixels: Int
    public let changedFraction: Double?
    public let beforePath: String?
    public let afterPath: String?
    public let diffPath: String?
    public let error: String?

    public init(
        status: String,
        changedPixels: Int = 0,
        totalPixels: Int = 0,
        changedFraction: Double? = nil,
        beforePath: String? = nil,
        afterPath: String? = nil,
        diffPath: String? = nil,
        error: String? = nil
    ) {
        self.status = status
        self.changedPixels = changedPixels
        self.totalPixels = totalPixels
        self.changedFraction = changedFraction
        self.beforePath = beforePath
        self.afterPath = afterPath
        self.diffPath = diffPath
        self.error = error
    }

    public var hasChanges: Bool { status == "changed" || status == "size_changed" }

    public var summaryLabel: String {
        switch status {
        case "match": return "Screenshot matches the baseline"
        case "baseline_created": return "Baseline screenshot saved"
        case "size_changed": return "Screenshot size changed"
        case "error": return "Visual diff failed: \(error ?? "unknown error")"
        default:
            let pct = changedFraction.map { String(format: "%.2f%%", $0 * 100) } ?? "n/a"
            return "\(changedPixels) px changed (\(pct))"
        }
    }

    public static func from(dictionary d: [String: Any]) -> ZRVisualDiff? {
        guard let status = d["status"] as? String else { return nil }
        return ZRVisualDiff(
            status: status,
            changedPixels: ParsedRPC.intValue(d["changed_pixels"]) ?? 0,
            totalPixels: ParsedRPC.intValue(d["total_pixels"]) ?? 0,
            changedFraction: doubleOrNil(d["changed_fraction"]),
            beforePath: d["before_path"] as? String,
            afterPath: d["after_path"] as? String,
            diffPath: d["diff_path"] as? String,
            error: d["error"] as? String
        )
    }

    private static func doubleOrNil(_ any: Any?) -> Double? {
        switch any {
        case let d as Double: return d
        case let n as NSNumber: return n.doubleValue
        default: return nil
        }
    }
}

/// One assertion outcome from a smoke test.
public struct ZRVerificationAssertion: Equatable, Sendable {
    public let expr: String
    public let ok: Bool
    public let detail: String?
}

/// One step of a verification run: build, lint, or smoke test.
public struct ZRVerificationStep: Equatable, Sendable, Identifiable {
    public enum State: String, Sendable, Equatable {
        case passed
        case failed
        case skipped
    }

    public let id: String
    public let command: String
    public let kind: String
    public let ok: Bool
    public let skipped: Bool
    public let exitCode: Int?
    public let durationMs: Int
    public let output: String
    public let assertions: [ZRVerificationAssertion]
    public let visual: ZRVisualDiff?

    public var state: State {
        if skipped { return .skipped }
        return ok ? .passed : .failed
    }

    public var kindTitle: String {
        switch kind {
        case "build": return "Build"
        case "lint": return "Lint"
        case "smoke": return "Smoke test"
        default: return "Check"
        }
    }

    public var durationLabel: String {
        durationMs >= 1000 ? String(format: "%.1fs", Double(durationMs) / 1000) : "\(durationMs)ms"
    }
}

/// A verification run that followed an accepted write (`verification/result`).
public struct ZRVerificationRun: Equatable, Sendable, Identifiable {
    public var id: String { reviewId }
    public let reviewId: String
    public let toolName: String
    public let server: String
    public let ok: Bool
    public let steps: [ZRVerificationStep]

    public var failedCount: Int { steps.filter { $0.state == .failed }.count }

    public var title: String {
        if steps.isEmpty { return "Verification" }
        return ok ? "Verification passed" : "Verification failed"
    }

    public static func from(params p: [String: Any]) -> ZRVerificationRun? {
        guard let reviewId = p["review_id"] as? String else { return nil }
        let rawResults = (p["results"] as? [[String: Any]]) ?? []
        let steps: [ZRVerificationStep] = rawResults.enumerated().map { index, row in
            let assertions: [ZRVerificationAssertion] = ((row["assertions"] as? [[String: Any]]) ?? []).map { item in
                ZRVerificationAssertion(
                    expr: (item["expr"] as? String) ?? "",
                    ok: (item["ok"] as? Bool) ?? false,
                    detail: item["detail"] as? String
                )
            }
            return ZRVerificationStep(
                id: "\(index)-\((row["command"] as? String) ?? "")",
                command: (row["command"] as? String) ?? "",
                kind: (row["kind"] as? String) ?? "check",
                ok: (row["ok"] as? Bool) ?? false,
                skipped: (row["skipped"] as? Bool) ?? false,
                exitCode: ParsedRPC.intValue(row["exit_code"]),
                durationMs: ParsedRPC.intValue(row["duration_ms"]) ?? 0,
                output: (row["output"] as? String) ?? "",
                assertions: assertions,
                visual: (row["visual"] as? [String: Any]).flatMap { ZRVisualDiff.from(dictionary: $0) }
            )
        }
        return ZRVerificationRun(
            reviewId: reviewId,
            toolName: (p["name"] as? String) ?? "",
            server: (p["server"] as? String) ?? "",
            ok: (p["ok"] as? Bool) ?? false,
            steps: steps
        )
    }
}

// MARK: - Review history (inline diffs)

public enum ZRReviewOutcome: String, Sendable, Equatable {
    case pending
    case accepted
    case rejected
    /// The turn ended without a decision we observed (for example a review timeout).
    case expired
}

/// A write review kept after the sheet closes, so the timeline can show its diff inline.
public struct ZRReviewRecord: Equatable, Sendable, Identifiable {
    public var id: String { reviewId }
    public let reviewId: String
    public let name: String
    public let server: String
    public let summary: String
    public let paths: [String]
    public let diffLines: [String]
    public let omitted: Int
    public var outcome: ZRReviewOutcome
    public let autoDecided: Bool

    public init(review: ZRPendingReview) {
        reviewId = review.reviewId
        name = review.name
        server = review.server
        summary = review.summary
        paths = review.paths
        diffLines = review.diffLines
        omitted = review.omitted
        autoDecided = review.isAutoDecided
        switch review.decision {
        case "accept": outcome = .accepted
        case "reject": outcome = .rejected
        default: outcome = .pending
        }
    }

    public var addedCount: Int {
        diffLines.reduce(0) { $0 + ($1.hasPrefix("+") && !$1.hasPrefix("+++") ? 1 : 0) }
    }

    public var removedCount: Int {
        diffLines.reduce(0) { $0 + ($1.hasPrefix("-") && !$1.hasPrefix("---") ? 1 : 0) }
    }

    public var fileCountLabel: String {
        "\(paths.count) file\(paths.count == 1 ? "" : "s")"
    }

    /// Classifies one unified-diff line for coloring.
    public enum LineKind: Sendable, Equatable {
        case added
        case removed
        case hunk
        case context
    }

    public static func lineKind(_ line: String) -> LineKind {
        if line.hasPrefix("+++") || line.hasPrefix("---") { return .context }
        if line.hasPrefix("@@") { return .hunk }
        if line.hasPrefix("+") { return .added }
        if line.hasPrefix("-") { return .removed }
        return .context
    }
}

// MARK: - Write timeline

/// One write in the chat timeline: its review (diff and outcome) plus the verification run
/// that followed it. Verification runs with no matching review stand alone.
public struct ZRWriteTimelineEvent: Identifiable, Equatable, Sendable {
    public let id: String
    public let review: ZRReviewRecord?
    public let verification: ZRVerificationRun?

    public static func build(
        reviews: [ZRReviewRecord],
        runs: [ZRVerificationRun],
        reviewLimit: Int = 8,
        standaloneLimit: Int = 5
    ) -> [ZRWriteTimelineEvent] {
        let recentReviews = Array(reviews.suffix(reviewLimit))
        var latestRunByReview: [String: ZRVerificationRun] = [:]
        for run in runs {
            latestRunByReview[run.reviewId] = run
        }
        var events = recentReviews.map { review in
            ZRWriteTimelineEvent(
                id: "review-\(review.reviewId)",
                review: review,
                verification: latestRunByReview[review.reviewId]
            )
        }
        let reviewIDs = Set(recentReviews.map(\.reviewId))
        for run in runs.suffix(standaloneLimit) where !reviewIDs.contains(run.reviewId) {
            events.append(ZRWriteTimelineEvent(id: "verify-\(run.reviewId)", review: nil, verification: run))
        }
        return events
    }
}

/// Which model took a mode-driven turn (orchestrator or hybrid), and the router's reason.
public struct ZRRoutingDecision: Equatable, Sendable {
    public let requestId: String
    public let mode: String
    public let target: String
    public let reason: String

    /// One transcript line. An empty target means the router found no model; the reason says why.
    public var summary: String {
        target.isEmpty ? "No model available (\(mode)): \(reason)" : "Routed to \(target) (\(mode)): \(reason)"
    }

    public static func from(params p: [String: Any]) -> ZRRoutingDecision? {
        guard let requestId = p["request_id"] as? String, let mode = p["mode"] as? String else { return nil }
        return ZRRoutingDecision(
            requestId: requestId,
            mode: mode,
            target: (p["target"] as? String) ?? "",
            reason: (p["reason"] as? String) ?? ""
        )
    }
}

