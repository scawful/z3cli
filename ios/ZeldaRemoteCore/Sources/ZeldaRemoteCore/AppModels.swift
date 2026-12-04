import Foundation

public struct ZRModelInfo: Equatable, Sendable, Identifiable {
    public var id: String { modelId }
    public let name: String
    public let modelId: String
    public let role: String
    public let loaded: Bool
    public let toolsEnabled: Bool

    public init(name: String, modelId: String, role: String, loaded: Bool, toolsEnabled: Bool) {
        self.name = name
        self.modelId = modelId
        self.role = role
        self.loaded = loaded
        self.toolsEnabled = toolsEnabled
    }

    public static func from(dictionary d: [String: Any]) -> ZRModelInfo? {
        let name = (d["name"] as? String) ?? ""
        let modelId = (d["model_id"] as? String) ?? name
        if name.isEmpty && modelId.isEmpty { return nil }
        let role = (d["role"] as? String) ?? ""
        let loaded = (d["loaded"] as? Bool) ?? (d["loaded"] as? NSNumber)?.boolValue ?? false
        let toolsEnabled = (d["tools_enabled"] as? Bool)
            ?? (d["tools_enabled"] as? NSNumber)?.boolValue ?? false
        return ZRModelInfo(
            name: name,
            modelId: modelId,
            role: role,
            loaded: loaded,
            toolsEnabled: toolsEnabled
        )
    }
}

public struct ZRAppConfig: Equatable, Sendable {
    public let version: String
    public let backend: String
    public let activeModel: String
    public let llamacppApiBase: String?
    public let llamacppModel: String?
    public let llamacppNode: String?
    public let studioModel: String?
    public let orchestratorModel: String?
    public let mode: String
    public let workspace: String
    public let romPath: String
    public let toolsEnabled: Bool
    public let toolsWrite: Bool?
    public let servers: [String]
    public let toolCount: Int
    public let warnings: [String]
    public let models: [ZRModelInfo]
    public let sessionPath: String
    public let focusFile: String?
    public let broadcastModels: [String]
    public var permissionRules: [String: Bool]?

    public init(params p: [String: Any]) {
        version = (p["version"] as? String) ?? ""
        backend = (p["backend"] as? String) ?? ""
        activeModel = (p["active_model"] as? String) ?? ""
        llamacppApiBase = p["llamacpp_api_base"] as? String
        llamacppModel = p["llamacpp_model"] as? String
        llamacppNode = p["llamacpp_node"] as? String
        studioModel = p["studio_model"] as? String
        orchestratorModel = p["orchestrator_model"] as? String
        mode = (p["mode"] as? String) ?? ""
        workspace = (p["workspace"] as? String) ?? ""
        romPath = (p["rom_path"] as? String) ?? ""
        toolsEnabled = (p["tools_enabled"] as? Bool) ?? (p["tools_enabled"] as? NSNumber)?.boolValue ?? false
        toolsWrite = (p["tools_write"] as? Bool) ?? (p["tools_write"] as? NSNumber)?.boolValue
        servers = (p["servers"] as? [String]) ?? []
        toolCount = ParsedRPC.intValue(p["tool_count"]) ?? 0
        warnings = (p["warnings"] as? [String]) ?? []
        if let rawModels = p["models"] as? [[String: Any]] {
            models = rawModels.compactMap { ZRModelInfo.from(dictionary: $0) }
        } else {
            models = []
        }
        sessionPath = (p["session_path"] as? String) ?? ""
        focusFile = p["focus_file"] as? String
        broadcastModels = (p["broadcast_models"] as? [String]) ?? []
        permissionRules = p["permission_rules"] as? [String: Bool]
    }

    /// Copy with updated permission rules (session allow/deny).
    public func withPermissionRules(_ rules: [String: Bool]?) -> ZRAppConfig {
        ZRAppConfig(
            version: version,
            backend: backend,
            activeModel: activeModel,
            llamacppApiBase: llamacppApiBase,
            llamacppModel: llamacppModel,
            llamacppNode: llamacppNode,
            studioModel: studioModel,
            orchestratorModel: orchestratorModel,
            mode: mode,
            workspace: workspace,
            romPath: romPath,
            toolsEnabled: toolsEnabled,
            toolsWrite: toolsWrite,
            servers: servers,
            toolCount: toolCount,
            warnings: warnings,
            models: models,
            sessionPath: sessionPath,
            focusFile: focusFile,
            broadcastModels: broadcastModels,
            permissionRules: rules
        )
    }

    private init(
        version: String,
        backend: String,
        activeModel: String,
        llamacppApiBase: String?,
        llamacppModel: String?,
        llamacppNode: String?,
        studioModel: String?,
        orchestratorModel: String?,
        mode: String,
        workspace: String,
        romPath: String,
        toolsEnabled: Bool,
        toolsWrite: Bool?,
        servers: [String],
        toolCount: Int,
        warnings: [String],
        models: [ZRModelInfo],
        sessionPath: String,
        focusFile: String?,
        broadcastModels: [String],
        permissionRules: [String: Bool]?
    ) {
        self.version = version
        self.backend = backend
        self.activeModel = activeModel
        self.llamacppApiBase = llamacppApiBase
        self.llamacppModel = llamacppModel
        self.llamacppNode = llamacppNode
        self.studioModel = studioModel
        self.orchestratorModel = orchestratorModel
        self.mode = mode
        self.workspace = workspace
        self.romPath = romPath
        self.toolsEnabled = toolsEnabled
        self.toolsWrite = toolsWrite
        self.servers = servers
        self.toolCount = toolCount
        self.warnings = warnings
        self.models = models
        self.sessionPath = sessionPath
        self.focusFile = focusFile
        self.broadcastModels = broadcastModels
        self.permissionRules = permissionRules
    }
}

public struct ZRMessage: Equatable, Sendable, Identifiable {
    public let id: String
    public let role: String
    public let content: String
    /// Unix time in seconds (backend sends ms since epoch).
    public let timestamp: TimeInterval
    public let model: String?
    public let thinking: String?
    public let durationMs: Int?
    public let toolName: String?
    public let toolServer: String?
    public let toolArguments: String?

    public init(
        id: String,
        role: String,
        content: String,
        timestamp: TimeInterval,
        model: String? = nil,
        thinking: String? = nil,
        durationMs: Int? = nil,
        toolName: String? = nil,
        toolServer: String? = nil,
        toolArguments: String? = nil
    ) {
        self.id = id
        self.role = role
        self.content = content
        self.timestamp = timestamp
        self.model = model
        self.thinking = thinking
        self.durationMs = durationMs
        self.toolName = toolName
        self.toolServer = toolServer
        self.toolArguments = toolArguments
    }

    public static func fromNotificationParams(_ p: [String: Any]) -> ZRMessage {
        let id = (p["id"] as? String) ?? "msg-\(UUID().uuidString)"
        let role = (p["role"] as? String) ?? "system"
        let content = (p["content"] as? String) ?? ""
        let rawMs: Double
        if let n = p["timestamp"] as? Double {
            rawMs = n
        } else if let n = p["timestamp"] as? Int {
            rawMs = Double(n)
        } else if let n = p["timestamp"] as? NSNumber {
            rawMs = n.doubleValue
        } else {
            rawMs = Date().timeIntervalSince1970 * 1000.0
        }
        let ts = rawMs / 1000.0
        return ZRMessage(
            id: id,
            role: role,
            content: content,
            timestamp: ts,
            model: p["model"] as? String,
            thinking: p["thinking"] as? String,
            durationMs: ParsedRPC.intValue(p["duration_ms"]),
            toolName: p["tool_name"] as? String,
            toolServer: p["tool_server"] as? String,
            toolArguments: p["tool_arguments"] as? String
        )
    }
}

public struct ZRPendingPermission: Equatable, Sendable {
    public let name: String
    public let server: String
    public let arguments: String
    /// Set when the permission mode already decided the call ("allow" or "deny"). Such
    /// notifications are informational and never open the approval sheet.
    public let decision: String?
    public let reason: String?

    public init(name: String, server: String, arguments: String, decision: String? = nil, reason: String? = nil) {
        self.name = name
        self.server = server
        self.arguments = arguments
        self.decision = decision
        self.reason = reason
    }

    public var isAutoDecided: Bool { decision != nil }

    public static func from(params p: [String: Any]) -> ZRPendingPermission? {
        guard let name = p["name"] as? String else { return nil }
        return ZRPendingPermission(
            name: name,
            server: (p["server"] as? String) ?? "",
            arguments: (p["arguments"] as? String) ?? "",
            decision: p["decision"] as? String,
            reason: p["reason"] as? String
        )
    }

    public var ruleKey: String {
        server.isEmpty ? name : "\(server):\(name)"
    }
}

public struct ZRPendingReview: Equatable, Sendable, Identifiable {
    public var id: String { reviewId }
    public let reviewId: String
    public let name: String
    public let server: String
    public let summary: String
    public let paths: [String]
    public let diffLines: [String]
    public let omitted: Int
    public let verificationCommands: [String]
    public let timeoutSeconds: Double?
    /// "accept" or "reject" when the permission mode or tool policy decided the review.
    public let decision: String?

    public var isAutoDecided: Bool { decision != nil }

    public init(
        reviewId: String,
        name: String,
        server: String,
        summary: String,
        paths: [String],
        diffLines: [String],
        omitted: Int,
        verificationCommands: [String],
        timeoutSeconds: Double?,
        decision: String? = nil
    ) {
        self.decision = decision
        self.reviewId = reviewId
        self.name = name
        self.server = server
        self.summary = summary
        self.paths = paths
        self.diffLines = diffLines
        self.omitted = omitted
        self.verificationCommands = verificationCommands
        self.timeoutSeconds = timeoutSeconds
    }

    public static func from(params p: [String: Any]) -> ZRPendingReview? {
        guard let reviewId = p["review_id"] as? String else { return nil }
        let timeout: Double?
        if let d = p["timeout_s"] as? Double {
            timeout = d
        } else if let n = p["timeout_s"] as? NSNumber {
            timeout = n.doubleValue
        } else {
            timeout = nil
        }
        return ZRPendingReview(
            reviewId: reviewId,
            name: (p["name"] as? String) ?? "",
            server: (p["server"] as? String) ?? "",
            summary: (p["summary"] as? String) ?? "",
            paths: (p["paths"] as? [String]) ?? [],
            diffLines: (p["diff_lines"] as? [String]) ?? [],
            omitted: ParsedRPC.intValue(p["omitted"]) ?? 0,
            verificationCommands: (p["verification_commands"] as? [String]) ?? [],
            timeoutSeconds: timeout,
            decision: p["decision"] as? String
        )
    }
}

public struct ZRSubagentRun: Equatable, Sendable, Identifiable {
    public let id: String
    public let name: String
    public let model: String
    public let provider: String
    public let depth: Int
    public let parentId: String?
    public var thinking: String
    public var content: String
    public var activeToolName: String?
    public var toolCalls: Int
    public var promptTokens: Int
    public var completionTokens: Int
    public var isDone: Bool
    public var error: String?
    public var cancelled: Bool
    public let startedAt: Date
    public var finishedAt: Date?

    public init(
        id: String,
        name: String,
        model: String,
        provider: String,
        depth: Int = 1,
        parentId: String? = nil,
        thinking: String = "",
        content: String = "",
        activeToolName: String? = nil,
        toolCalls: Int = 0,
        promptTokens: Int = 0,
        completionTokens: Int = 0,
        isDone: Bool = false,
        error: String? = nil,
        cancelled: Bool = false,
        startedAt: Date = Date(),
        finishedAt: Date? = nil
    ) {
        self.id = id
        self.name = name
        self.model = model
        self.provider = provider
        self.depth = depth
        self.parentId = parentId
        self.thinking = thinking
        self.content = content
        self.activeToolName = activeToolName
        self.toolCalls = toolCalls
        self.promptTokens = promptTokens
        self.completionTokens = completionTokens
        self.isDone = isDone
        self.error = error
        self.cancelled = cancelled
        self.startedAt = startedAt
        self.finishedAt = finishedAt
    }
}

public struct ZRToolTraceEvent: Equatable, Sendable, Identifiable {
    public let id: String
    public let callId: String?
    public let name: String
    public let server: String
    public let arguments: String
    public var result: String?
    public let startedAt: Date
    public var finishedAt: Date?

    public init(
        id: String = UUID().uuidString,
        callId: String? = nil,
        name: String,
        server: String = "",
        arguments: String = "",
        result: String? = nil,
        startedAt: Date = Date(),
        finishedAt: Date? = nil
    ) {
        self.id = id
        self.callId = callId
        self.name = name
        self.server = server
        self.arguments = arguments
        self.result = result
        self.startedAt = startedAt
        self.finishedAt = finishedAt
    }
}
