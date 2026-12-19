import Combine
import Foundation

/// Ports `useBackend` state transitions for native SwiftUI across WebSocket, stdio, and OpenAI HTTP harnesses.
@MainActor
public final class BackendStore: ObservableObject {
    @Published public private(set) var config: ZRAppConfig?
    @Published public private(set) var activeProfile: HarnessProfile?
    @Published public private(set) var connectionState: ZRConnectionState = .disconnected
    @Published public private(set) var messages: [ZRMessage] = []
    @Published public private(set) var streamingContent = ""
    @Published public private(set) var streamingThinking = ""
    @Published public private(set) var isStreaming = false
    @Published public private(set) var activeToolName: String?
    @Published public private(set) var activeToolServer: String?
    @Published public private(set) var activeToolStartedAt: Date?
    @Published public private(set) var promptTokens = 0
    @Published public private(set) var completionTokens = 0
    @Published public private(set) var lastTurnDurationMs: Int?
    @Published public private(set) var lastTurnTokensPerSec: Double?
    @Published public private(set) var error: String?
    @Published public private(set) var pendingPermission: ZRPendingPermission?
    @Published public private(set) var pendingReview: ZRPendingReview?
    @Published public private(set) var subagentRuns: [ZRSubagentRun] = []
    @Published public private(set) var toolEvents: [ZRToolTraceEvent] = []
    @Published public private(set) var stderrLog: [String] = []
    @Published public private(set) var permissionMode: ZRPermissionMode = .manual
    @Published public private(set) var checkpoints: [ZRCheckpoint] = []
    @Published public private(set) var usage: ZRUsageSnapshot = .empty
    /// Model that took the most recent mode-driven turn (orchestrator or hybrid), if any.
    @Published public private(set) var lastRouting: ZRRoutingDecision?
    /// Most recent verification runs after accepted writes, newest last.
    @Published public private(set) var verificationRuns: [ZRVerificationRun] = []
    static let maxVerificationRuns = 20
    /// Write reviews kept for inline diffs, newest last.
    @Published public private(set) var reviewHistory: [ZRReviewRecord] = []
    static let maxReviewRecords = 30

    /// Legacy WebSocket client kept public for existing iOS callers (`ZeldaRemote`).
    public let client: BackendClient

    private let wsTransport: WebSocketHarnessTransport
    private var transport: HarnessTransport
    private var cancelledStreaming = false
    private var chatWaiter: CheckedContinuation<Void, Error>?
    private var messageCounter = 0
    private var turnStartedAt: Date?
    private let maxStderrLines = 400

    public init() {
        let ws = WebSocketHarnessTransport()
        self.wsTransport = ws
        self.client = ws.client
        self.transport = ws
        wireTransport(ws)
    }

    private func wireTransport(_ active: HarnessTransport) {
        active.onNotification = { [weak self] parsed in
            Task { @MainActor in
                self?.handleNotification(parsed)
            }
        }
        active.onStderr = { [weak self] line in
            Task { @MainActor in
                self?.appendStderr(line)
            }
        }
        active.onDisconnect = { [weak self] reason in
            Task { @MainActor in
                guard let self else { return }
                self.connectionState = .disconnected
                if self.isStreaming {
                    self.isStreaming = false
                    self.activeToolName = nil
                    self.activeToolServer = nil
                    self.activeToolStartedAt = nil
                    self.rejectChatWaiter(reason ?? "Harness disconnected")
                }
                if let reason, !reason.isEmpty {
                    self.addSystemMessage(reason)
                }
            }
        }
    }

    private func appendStderr(_ line: String) {
        stderrLog.append(line)
        if stderrLog.count > maxStderrLines {
            stderrLog.removeFirst(stderrLog.count - maxStderrLines)
        }
    }

    private func nextLocalMessageId() -> String {
        messageCounter += 1
        return "local-\(messageCounter)"
    }

    public func connect(url: URL, bearerToken: String) {
        disconnect()
        error = nil
        connectionState = .connecting
        transport = wsTransport
        wireTransport(wsTransport)
        client.connect(url: url, bearerToken: bearerToken)
    }

    public func connect(profile: HarnessProfile) async {
        disconnect()
        error = nil
        activeProfile = profile
        connectionState = .connecting
        let next = HarnessTransportFactory.makeTransport(for: profile)
        transport = next
        wireTransport(next)
        do {
            try await next.connect(profile: profile)
            if connectionState == .connecting && profile.kind == .webSocketBridge {
                connectionState = .connected
            }
        } catch {
            connectionState = .error
            self.error = error.localizedDescription
            addSystemMessage("Connect error (\(profile.name)): \(error.localizedDescription)")
        }
    }

    public func restartActiveHarness() async {
        guard let profile = activeProfile else { return }
        await connect(profile: profile)
    }

    public func disconnect() {
        transport.onNotification = nil
        transport.onStderr = nil
        transport.onDisconnect = nil
        transport.disconnect()
        connectionState = .disconnected
        isStreaming = false
        pendingPermission = nil
        pendingReview = nil
        activeToolName = nil
        activeToolServer = nil
        activeToolStartedAt = nil
        if chatWaiter != nil {
            rejectChatWaiter("Disconnected")
        }
    }

    public func sendMessage(_ text: String, model: String? = nil) async throws {
        guard transport.isConnected else {
            throw BackendClientError.disconnected
        }
        if chatWaiter != nil {
            throw NSError(
                domain: "BackendStore",
                code: 1,
                userInfo: [NSLocalizedDescriptionKey: "Already streaming a chat response"]
            )
        }
        cancelledStreaming = false
        streamingContent = ""
        streamingThinking = ""
        isStreaming = true
        turnStartedAt = Date()
        error = nil
        messages.append(
            ZRMessage(
                id: nextLocalMessageId(),
                role: "user",
                content: text,
                timestamp: Date().timeIntervalSince1970
            )
        )
        try await transport.chat(message: text, model: model)
        try await withCheckedThrowingContinuation { (cont: CheckedContinuation<Void, Error>) in
            chatWaiter = cont
        }
    }

    public func cancelStream() async throws {
        cancelledStreaming = true
        activeToolName = nil
        activeToolServer = nil
        activeToolStartedAt = nil
        try await transport.cancelStream()
    }

    public func sendCommand(cmd: String, args: [String] = []) async throws -> Any? {
        try await transport.command(cmd: cmd, args: args)
    }

    public func switchModel(_ modelName: String) async throws -> Any? {
        try await sendCommand(cmd: "/model", args: [modelName])
    }

    public func switchMode(_ mode: String) async throws -> Any? {
        try await sendCommand(cmd: "/mode", args: [mode])
    }

    public func switchBackend(_ backend: String) async throws -> Any? {
        try await sendCommand(cmd: "/backend", args: [backend])
    }

    public func switchRoute(_ target: String) async throws -> Any? {
        try await sendCommand(cmd: "/route", args: [target])
    }

    public func newSession() async throws {
        _ = try? await sendCommand(cmd: "/reset", args: ["all"])
        clearTranscript()
    }

    public func clearTranscript() {
        messages.removeAll()
        subagentRuns.removeAll()
        toolEvents.removeAll()
        verificationRuns.removeAll()
        lastRouting = nil
        reviewHistory.removeAll()
        streamingContent = ""
        streamingThinking = ""
        lastTurnDurationMs = nil
        lastTurnTokensPerSec = nil
        error = nil
    }

    public func clearStderrLog() {
        stderrLog.removeAll()
    }

    /// JSON-RPC `models` (not a slash command on the Python serve loop).
    public func fetchModelsList() async throws -> Any? {
        try await transport.request(method: "models", params: nil)
    }

    /// JSON-RPC `status` (same payload shape as `ready`).
    public func fetchStatusRPC() async throws -> Any? {
        let res = try await transport.request(method: "status", params: nil)
        if let dict = res as? [String: Any] {
            handleNotification(.notification(method: "ready", params: dict))
        }
        return res
    }

    public func addSystemMessage(_ content: String) {
        messages.append(
            ZRMessage(
                id: nextLocalMessageId(),
                role: "system",
                content: content,
                timestamp: Date().timeIntervalSince1970
            )
        )
    }

    public func approveTool() async throws {
        pendingPermission = nil
        _ = try await transport.command(cmd: "tool/decision", args: [ToolPermissionDecision.allowOnce.rawValue])
    }

    public func approveToolForSession() async throws {
        let key = pendingPermission?.ruleKey
        pendingPermission = nil
        _ = try await transport.command(cmd: "tool/decision", args: [ToolPermissionDecision.allowSession.rawValue])
        if let key, let cfg = config {
            var rules = cfg.permissionRules ?? [:]
            rules[key] = true
            config = cfg.withPermissionRules(rules)
        }
    }

    public func denyTool() async throws {
        pendingPermission = nil
        _ = try await transport.command(cmd: "tool/decision", args: [ToolPermissionDecision.denyOnce.rawValue])
    }

    public func denyToolForSession() async throws {
        let key = pendingPermission?.ruleKey
        pendingPermission = nil
        _ = try await transport.command(cmd: "tool/decision", args: [ToolPermissionDecision.denySession.rawValue])
        if let key, let cfg = config {
            var rules = cfg.permissionRules ?? [:]
            rules[key] = false
            config = cfg.withPermissionRules(rules)
        }
    }

    public func acceptReview() async throws {
        guard let review = pendingReview else { return }
        pendingReview = nil
        setReviewOutcome(review.reviewId, .accepted)
        _ = try await transport.command(cmd: "tool/review", args: [review.reviewId, "accept"])
    }

    public func rejectReview() async throws {
        guard let review = pendingReview else { return }
        pendingReview = nil
        setReviewOutcome(review.reviewId, .rejected)
        _ = try await transport.command(cmd: "tool/review", args: [review.reviewId, "reject"])
    }

    /// Switch the backend permission mode (`/permission-mode`). The ready notification confirms it.
    public func setPermissionMode(_ mode: ZRPermissionMode) async throws {
        permissionMode = mode
        do {
            _ = try await sendCommand(cmd: "/permission-mode", args: [mode.rawValue])
        } catch {
            self.error = error.localizedDescription
            throw error
        }
    }

    /// Restore files changed by a checkpoint. Pass `force` to overwrite files edited after the turn.
    public func rewindCheckpoint(_ checkpointId: String, force: Bool = false) async throws {
        var args = [checkpointId]
        if force { args.append("--force") }
        do {
            _ = try await sendCommand(cmd: "/rewind", args: args)
            addSystemMessage("Rewound checkpoint \(checkpointId.isEmpty ? "(latest)" : checkpointId).")
        } catch {
            self.error = error.localizedDescription
            throw error
        }
    }

    /// Set the session token budget. Zero turns the budget off.
    public func setTokenBudget(_ tokens: Int) async throws {
        _ = try await sendCommand(cmd: "/budget", args: [tokens > 0 ? String(tokens) : "off"])
    }

    /// Leave plan mode, switch to accept-edits, and ask the model to carry out the plan it just wrote.
    public func approvePlanAndImplement() async throws {
        try await setPermissionMode(.acceptEdits)
        try await sendMessage("Carry out the plan above. Make the edits and verify them.")
    }

    public func ingestNotificationForTesting(_ parsed: ParsedRPC) {
        handleNotification(parsed)
    }

    private func appendReviewRecord(_ record: ZRReviewRecord) {
        reviewHistory.append(record)
        if reviewHistory.count > Self.maxReviewRecords {
            reviewHistory.removeFirst(reviewHistory.count - Self.maxReviewRecords)
        }
    }

    private func setReviewOutcome(_ reviewId: String, _ outcome: ZRReviewOutcome) {
        guard let idx = reviewHistory.firstIndex(where: { $0.reviewId == reviewId }) else { return }
        reviewHistory[idx].outcome = outcome
    }

    /// Reviews still pending when a turn ends were resolved without a decision we saw.
    private func expirePendingReviews() {
        for idx in reviewHistory.indices where reviewHistory[idx].outcome == .pending {
            reviewHistory[idx].outcome = .expired
        }
    }

    private func resolveChatWaiter() {
        let waiter = chatWaiter
        chatWaiter = nil
        waiter?.resume()
    }

    private func rejectChatWaiter(_ message: String) {
        let waiter = chatWaiter
        chatWaiter = nil
        waiter?.resume(throwing: NSError(
            domain: "BackendStore",
            code: 2,
            userInfo: [NSLocalizedDescriptionKey: message]
        ))
    }

    private func handleNotification(_ parsed: ParsedRPC) {
        guard case let .notification(method, params) = parsed else { return }
        switch RPCNotificationMethod(wire: method) {
        case .ready:
            connectionState = .ready
            promptTokens = intParam(params["prompt_tokens"]) ?? 0
            completionTokens = intParam(params["completion_tokens"]) ?? 0
            config = ZRAppConfig(params: params)
            if let raw = params["permission_mode"] as? String, let mode = ZRPermissionMode(rawValue: raw) {
                permissionMode = mode
            }
            if let rawCheckpoints = params["checkpoints"] as? [[String: Any]] {
                checkpoints = rawCheckpoints.compactMap { ZRCheckpoint.from(dictionary: $0) }
            }
            if let rawUsage = params["usage"] as? [String: Any] {
                usage = ZRUsageSnapshot.from(dictionary: rawUsage)
            }
        case .message:
            var msg = ZRMessage.fromNotificationParams(params)
            if msg.role == "user",
               let lastIdx = messages.lastIndex(where: { $0.role == "user" }),
               messages[lastIdx].content == msg.content,
               abs(messages[lastIdx].timestamp - msg.timestamp) < 30
            {
                messages[lastIdx] = msg
                return
            }
            if msg.role == "assistant" {
                if msg.thinking == nil && !streamingThinking.isEmpty {
                    msg = ZRMessage(
                        id: msg.id,
                        role: msg.role,
                        content: msg.content,
                        timestamp: msg.timestamp,
                        model: msg.model,
                        thinking: streamingThinking,
                        durationMs: msg.durationMs,
                        toolName: msg.toolName,
                        toolServer: msg.toolServer,
                        toolArguments: msg.toolArguments
                    )
                }
                streamingContent = ""
                streamingThinking = ""
            }
            messages.append(msg)
        case .thinking:
            if !cancelledStreaming, let delta = params["delta"] as? String {
                streamingThinking += delta
            }
        case .text:
            if !cancelledStreaming, let delta = params["delta"] as? String {
                streamingContent += delta
            }
        case .toolCall:
            let name = (params["name"] as? String) ?? "tool"
            let server = (params["server"] as? String) ?? ""
            let arguments = (params["arguments"] as? String) ?? ""
            let callId = params["call_id"] as? String
            activeToolName = name
            activeToolServer = server
            activeToolStartedAt = Date()
            toolEvents.append(
                ZRToolTraceEvent(
                    callId: callId,
                    name: name,
                    server: server,
                    arguments: arguments
                )
            )
        case .toolResult:
            let name = (params["name"] as? String) ?? ""
            let result = (params["result"] as? String) ?? ""
            let callId = params["call_id"] as? String
            if let idx = toolEvents.lastIndex(where: { row in
                row.finishedAt == nil && ((callId != nil && row.callId == callId) || row.name == name)
            }) {
                toolEvents[idx].result = result
                toolEvents[idx].finishedAt = Date()
            } else {
                toolEvents.append(
                    ZRToolTraceEvent(
                        callId: callId,
                        name: name,
                        server: (params["server"] as? String) ?? "",
                        result: result,
                        finishedAt: Date()
                    )
                )
            }
            activeToolName = nil
            activeToolServer = nil
            activeToolStartedAt = nil
        case .done:
            expirePendingReviews()
            if cancelledStreaming {
                cancelledStreaming = false
                streamingContent = ""
                streamingThinking = ""
                isStreaming = false
                activeToolName = nil
                activeToolServer = nil
                activeToolStartedAt = nil
                turnStartedAt = nil
                resolveChatWaiter()
                return
            }
            let pt = intParam(params["prompt_tokens"]) ?? 0
            let ct = intParam(params["completion_tokens"]) ?? 0
            promptTokens += pt
            completionTokens += ct
            if let started = turnStartedAt {
                let elapsed = max(0.001, Date().timeIntervalSince(started))
                lastTurnDurationMs = Int(elapsed * 1000.0)
                lastTurnTokensPerSec = ct > 0 ? Double(ct) / elapsed : nil
            }
            turnStartedAt = nil
            streamingContent = ""
            streamingThinking = ""
            isStreaming = false
            activeToolName = nil
            activeToolServer = nil
            activeToolStartedAt = nil
            resolveChatWaiter()
        case .permissionRequest:
            guard let request = ZRPendingPermission.from(params: params) else { return }
            if request.isAutoDecided {
                // The permission mode already decided this call. Only surface denials,
                // so the user can see why a tool did not run.
                if request.decision == "deny" {
                    addSystemMessage("Blocked (\(permissionMode.title)): \(request.server.isEmpty ? request.name : "\(request.server) · \(request.name)")"
                        + (request.reason.map { " — \($0)" } ?? ""))
                }
            } else {
                pendingPermission = request
            }
        case .reviewRequest:
            guard let review = ZRPendingReview.from(params: params) else { return }
            appendReviewRecord(ZRReviewRecord(review: review))
            if !review.isAutoDecided {
                pendingReview = review
            }
        case .routingDecision:
            guard let decision = ZRRoutingDecision.from(params: params) else { return }
            lastRouting = decision
            addSystemMessage(decision.summary)
        case .verificationResult:
            guard let run = ZRVerificationRun.from(params: params) else { return }
            verificationRuns.append(run)
            if verificationRuns.count > Self.maxVerificationRuns {
                verificationRuns.removeFirst(verificationRuns.count - Self.maxVerificationRuns)
            }
        case .contextCompacted:
            let beforeTok = intParam(params["tokens_before"]) ?? 0
            let afterTok = intParam(params["tokens_after"]) ?? 0
            let replaced = intParam(params["replaced"]) ?? 0
            addSystemMessage("Context compacted (\(replaced) msgs, \(beforeTok) -> \(afterTok) tok)")
        case .subagentStart:
            guard let id = params["id"] as? String else { return }
            let run = ZRSubagentRun(
                id: id,
                name: (params["name"] as? String) ?? "subagent",
                model: (params["model"] as? String) ?? "",
                provider: (params["provider"] as? String) ?? "",
                depth: intParam(params["depth"]) ?? 1,
                parentId: params["parent_id"] as? String
            )
            if let idx = subagentRuns.firstIndex(where: { $0.id == id }) {
                subagentRuns[idx] = run
            } else {
                subagentRuns.append(run)
            }
        case .subagentThinking:
            guard let id = params["id"] as? String,
                  let delta = params["delta"] as? String,
                  let idx = subagentRuns.firstIndex(where: { $0.id == id })
            else { return }
            subagentRuns[idx].thinking += delta
        case .subagentText:
            guard let id = params["id"] as? String,
                  let delta = params["delta"] as? String,
                  let idx = subagentRuns.firstIndex(where: { $0.id == id })
            else { return }
            subagentRuns[idx].content += delta
        case .subagentToolCall:
            guard let id = params["id"] as? String,
                  let idx = subagentRuns.firstIndex(where: { $0.id == id })
            else { return }
            subagentRuns[idx].activeToolName = params["name"] as? String
        case .subagentToolResult:
            guard let id = params["id"] as? String,
                  let idx = subagentRuns.firstIndex(where: { $0.id == id })
            else { return }
            subagentRuns[idx].activeToolName = nil
        case .subagentDone:
            guard let id = params["id"] as? String,
                  let idx = subagentRuns.firstIndex(where: { $0.id == id })
            else { return }
            if let finalText = params["text"] as? String, !finalText.isEmpty {
                subagentRuns[idx].content = finalText
            }
            subagentRuns[idx].promptTokens = intParam(params["prompt_tokens"]) ?? subagentRuns[idx].promptTokens
            subagentRuns[idx].completionTokens = intParam(params["completion_tokens"]) ?? subagentRuns[idx].completionTokens
            subagentRuns[idx].toolCalls = intParam(params["tool_calls"]) ?? subagentRuns[idx].toolCalls
            subagentRuns[idx].error = params["error"] as? String
            subagentRuns[idx].cancelled = (params["cancelled"] as? Bool) ?? false
            subagentRuns[idx].activeToolName = nil
            subagentRuns[idx].isDone = true
            subagentRuns[idx].finishedAt = Date()
        case .subagentError:
            guard let id = params["id"] as? String else { return }
            let message = (params["message"] as? String) ?? "Subagent error"
            if let idx = subagentRuns.firstIndex(where: { $0.id == id }) {
                subagentRuns[idx].error = message
                subagentRuns[idx].isDone = true
                subagentRuns[idx].activeToolName = nil
                subagentRuns[idx].finishedAt = Date()
            }
        case .error:
            activeToolName = nil
            activeToolServer = nil
            activeToolStartedAt = nil
            turnStartedAt = nil
            cancelledStreaming = false
            streamingContent = ""
            streamingThinking = ""
            let msg = (params["message"] as? String) ?? "Unknown error"
            error = msg
            isStreaming = false
            if chatWaiter != nil {
                rejectChatWaiter(msg)
            }
        default:
            break
        }
    }

    private func intParam(_ any: Any?) -> Int? {
        ParsedRPC.intValue(any)
    }
}
