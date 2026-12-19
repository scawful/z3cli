import Foundation

/// Lifecycle of the active harness connection. Replaces the stringly typed state
/// that views used to compare against literal `"ready"` / `"connected"` values.
public enum ZRConnectionState: String, Sendable, Equatable, CaseIterable {
    case disconnected
    case connecting
    case connected
    case ready
    case error

    /// The harness answered and can take chat turns.
    public var isLive: Bool {
        self == .ready || self == .connected
    }

    /// Live, or still negotiating.
    public var isActive: Bool {
        isLive || self == .connecting
    }
}

/// Answer to a pending tool permission request. Raw values are the wire format
/// expected by `tool/decision` in `z3cli --serve`.
public enum ToolPermissionDecision: String, Sendable, Equatable, CaseIterable {
    case allowOnce = "allow-once"
    case allowSession = "allow-session"
    case denyOnce = "deny-once"
    case denySession = "deny-session"

    public var isAllow: Bool {
        self == .allowOnce || self == .allowSession
    }

    /// Whether the decision persists as a sticky rule for the rest of the session.
    public var isSticky: Bool {
        self == .allowSession || self == .denySession
    }
}

/// Notification methods emitted by `z3cli --serve`. Unknown methods are kept as
/// `.other` so newer backends do not break older clients.
public enum RPCNotificationMethod: Equatable, Sendable {
    case ready
    case message
    case thinking
    case text
    case toolCall
    case toolResult
    case done
    case permissionRequest
    case reviewRequest
    case verificationResult
    case routingDecision
    case contextCompacted
    case subagentStart
    case subagentThinking
    case subagentText
    case subagentToolCall
    case subagentToolResult
    case subagentDone
    case subagentError
    case error
    case other(String)

    public init(wire: String) {
        switch wire {
        case "ready": self = .ready
        case "message": self = .message
        case "thinking": self = .thinking
        case "text": self = .text
        case "tool_call": self = .toolCall
        case "tool_result": self = .toolResult
        case "done": self = .done
        case "tool/permission_request": self = .permissionRequest
        case "tool/review_request": self = .reviewRequest
        case "verification/result": self = .verificationResult
        case "routing/decision": self = .routingDecision
        case "context_compacted": self = .contextCompacted
        case "subagent/start": self = .subagentStart
        case "subagent/thinking": self = .subagentThinking
        case "subagent/text": self = .subagentText
        case "subagent/tool_call": self = .subagentToolCall
        case "subagent/tool_result": self = .subagentToolResult
        case "subagent/done": self = .subagentDone
        case "subagent/error": self = .subagentError
        case "error": self = .error
        default: self = .other(wire)
        }
    }
}
