import Foundation

public struct ParsedSSEChunk: Equatable, Sendable {
    public let contentDelta: String?
    public let reasoningDelta: String?
    public let model: String?
    public let promptTokens: Int?
    public let completionTokens: Int?
    public let finishReason: String?
    public let isDone: Bool

    public init(
        contentDelta: String? = nil,
        reasoningDelta: String? = nil,
        model: String? = nil,
        promptTokens: Int? = nil,
        completionTokens: Int? = nil,
        finishReason: String? = nil,
        isDone: Bool = false
    ) {
        self.contentDelta = contentDelta
        self.reasoningDelta = reasoningDelta
        self.model = model
        self.promptTokens = promptTokens
        self.completionTokens = completionTokens
        self.finishReason = finishReason
        self.isDone = isDone
    }
}

public enum HarnessTransportError: Error, LocalizedError {
    case disconnected
    case invalidProfile(String)
    case processLaunchFailed(String)
    case httpError(Int, String)
    case unsupported(String)

    public var errorDescription: String? {
        switch self {
        case .disconnected:
            return "Harness is not connected."
        case let .invalidProfile(msg):
            return msg
        case let .processLaunchFailed(msg):
            return "Failed to start harness process: \(msg)"
        case let .httpError(code, body):
            return "HTTP \(code): \(body)"
        case let .unsupported(msg):
            return msg
        }
    }
}

@MainActor
public protocol HarnessTransport: AnyObject {
    var isConnected: Bool { get }
    var onNotification: ((ParsedRPC) -> Void)? { get set }
    var onStderr: ((String) -> Void)? { get set }
    var onDisconnect: ((String?) -> Void)? { get set }

    func connect(profile: HarnessProfile) async throws
    func disconnect()
    func chat(message: String, model: String?) async throws
    func command(cmd: String, args: [String]) async throws -> Any?
    func request(method: String, params: [String: Any]?) async throws -> Any?
    func cancelStream() async throws
    func shutdownBackend() async throws
}

public enum HarnessTransportFactory {
    @MainActor
    public static func makeTransport(for profile: HarnessProfile) -> HarnessTransport {
        switch profile.kind {
        case .z3cliStdio, .customJSONRPCStdio:
            #if os(macOS)
            return StdioProcessHarnessTransport()
            #else
            return WebSocketHarnessTransport()
            #endif
        case .openAICompatibleHTTP:
            return OpenAICompatibleHarnessTransport()
        case .webSocketBridge:
            return WebSocketHarnessTransport()
        }
    }
}

@MainActor
public final class WebSocketHarnessTransport: HarnessTransport {
    public let client = BackendClient()

    public var isConnected: Bool { client.isConnected }
    public var onNotification: ((ParsedRPC) -> Void)? {
        get { client.onNotification }
        set { client.onNotification = newValue }
    }
    public var onStderr: ((String) -> Void)?
    public var onDisconnect: ((String?) -> Void)? {
        get { client.onDisconnect }
        set { client.onDisconnect = newValue }
    }

    public init() {}

    public func connect(profile: HarnessProfile) async throws {
        let urlString = profile.endpointURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: urlString), url.scheme != nil else {
            throw HarnessTransportError.invalidProfile("Invalid WebSocket URL: \(urlString)")
        }
        let token = profile.apiKey.isEmpty ? BridgeConnectionDefaults.loadToken() : profile.apiKey
        client.connect(url: url, bearerToken: token)
    }

    public func disconnect() {
        client.disconnect()
    }

    public func chat(message: String, model: String?) async throws {
        try await client.chat(message: message, model: model)
    }

    public func command(cmd: String, args: [String]) async throws -> Any? {
        try await client.command(cmd: cmd, args: args)
    }

    public func request(method: String, params: [String: Any]?) async throws -> Any? {
        try await client.request(method: method, params: params)
    }

    public func cancelStream() async throws {
        try await client.cancelStream()
    }

    public func shutdownBackend() async throws {
        try await client.shutdownBackend()
    }
}

@MainActor
public final class OpenAICompatibleHarnessTransport: HarnessTransport {
    public var isConnected: Bool { connected }
    public var onNotification: ((ParsedRPC) -> Void)?
    public var onStderr: ((String) -> Void)?
    public var onDisconnect: ((String?) -> Void)?

    private var connected = false
    private var activeProfile: HarnessProfile?
    private var activeModel: String = ""
    private var conversation: [[String: String]] = []
    private var streamTask: Task<Void, Never>?

    public init() {}

    public func connect(profile: HarnessProfile) async throws {
        disconnect()
        let baseURLString = profile.openAIBaseURLString
        guard let modelsURL = URL(string: "\(baseURLString)/models") else {
            throw HarnessTransportError.invalidProfile("Invalid OpenAI base URL: \(profile.endpointURL)")
        }
        var request = URLRequest(url: modelsURL)
        request.timeoutInterval = 8
        if !profile.apiKey.isEmpty {
            request.setValue("Bearer \(profile.apiKey)", forHTTPHeaderField: "Authorization")
        }

        let (data, response) = try await URLSession.shared.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw HarnessTransportError.httpError(0, "Invalid HTTP response")
        }
        guard (200 ..< 300).contains(http.statusCode) else {
            let body = String(data: data, encoding: .utf8) ?? ""
            throw HarnessTransportError.httpError(http.statusCode, body)
        }

        var discoveredIDs: [String] = []
        if let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let list = json["data"] as? [[String: Any]]
        {
            discoveredIDs = list.compactMap { $0["id"] as? String }
        }

        activeProfile = profile
        activeModel = profile.modelName.isEmpty ? (discoveredIDs.first ?? "local-model") : profile.modelName
        connected = true
        conversation = []

        let modelDicts: [[String: Any]] = (discoveredIDs.isEmpty ? [activeModel] : discoveredIDs).map { id in
            [
                "name": id,
                "model_id": id,
                "role": "OpenAI-compatible endpoint",
                "loaded": true,
                "tools_enabled": false,
            ]
        }
        let readyParams: [String: Any] = [
            "version": "openai-http",
            "backend": "openai-http",
            "active_model": activeModel,
            "mode": "direct",
            "workspace": profile.workingDirectory,
            "rom_path": "",
            "tools_enabled": false,
            "tools_write": false,
            "servers": [String](),
            "tool_count": 0,
            "warnings": [String](),
            "models": modelDicts,
            "session_path": "memory://openai-sse",
        ]
        onNotification?(.notification(method: "ready", params: readyParams))
    }

    public func disconnect() {
        streamTask?.cancel()
        streamTask = nil
        connected = false
        conversation = []
    }

    public func chat(message: String, model: String?) async throws {
        guard connected, let profile = activeProfile else {
            throw HarnessTransportError.disconnected
        }
        let requestedModel = (model?.isEmpty == false ? model! : activeModel)
        activeModel = requestedModel
        conversation.append(["role": "user", "content": message])

        guard let chatURL = URL(string: "\(profile.openAIBaseURLString)/chat/completions") else {
            throw HarnessTransportError.invalidProfile("Invalid OpenAI chat URL")
        }

        var urlRequest = URLRequest(url: chatURL)
        urlRequest.httpMethod = "POST"
        urlRequest.timeoutInterval = 300
        urlRequest.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if !profile.apiKey.isEmpty {
            urlRequest.setValue("Bearer \(profile.apiKey)", forHTTPHeaderField: "Authorization")
        }

        let payload: [String: Any] = [
            "model": requestedModel,
            "messages": conversation,
            "temperature": 0.2,
            "stream": true,
            "stream_options": ["include_usage": true],
        ]
        urlRequest.httpBody = try JSONSerialization.data(withJSONObject: payload)

        streamTask?.cancel()
        streamTask = Task { [weak self] in
            guard let self else { return }
            let startedAt = Date()
            var accumulatedContent = ""
            var accumulatedThinking = ""
            var promptTokens = 0
            var completionTokens = 0
            var finishReason = "stop"

            do {
                let (bytes, response) = try await URLSession.shared.bytes(for: urlRequest)
                if let http = response as? HTTPURLResponse, !(200 ..< 300).contains(http.statusCode) {
                    throw HarnessTransportError.httpError(http.statusCode, "OpenAI SSE request rejected")
                }

                for try await rawLine in bytes.lines {
                    if Task.isCancelled { break }
                    guard let chunk = Self.parseSSELine(rawLine) else { continue }
                    if let r = chunk.reasoningDelta, !r.isEmpty {
                        accumulatedThinking += r
                        onNotification?(.notification(method: "thinking", params: ["delta": r]))
                    }
                    if let c = chunk.contentDelta, !c.isEmpty {
                        accumulatedContent += c
                        onNotification?(.notification(method: "text", params: ["delta": c]))
                    }
                    if let pt = chunk.promptTokens {
                        promptTokens = pt
                    }
                    if let ct = chunk.completionTokens {
                        completionTokens = ct
                    }
                    if let fr = chunk.finishReason {
                        finishReason = fr
                    }
                    if chunk.isDone {
                        break
                    }
                }

                if Task.isCancelled {
                    onNotification?(.notification(method: "done", params: [
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "end_status": "cancelled",
                    ]))
                    return
                }

                let elapsedMs = max(1, Int(Date().timeIntervalSince(startedAt) * 1000.0))
                if !accumulatedContent.isEmpty || !accumulatedThinking.isEmpty {
                    conversation.append(["role": "assistant", "content": accumulatedContent])
                    onNotification?(.notification(method: "message", params: [
                        "id": "openai-\(UUID().uuidString)",
                        "role": "assistant",
                        "content": accumulatedContent,
                        "thinking": accumulatedThinking,
                        "timestamp": Int(Date().timeIntervalSince1970 * 1000.0),
                        "model": requestedModel,
                        "duration_ms": elapsedMs,
                    ]))
                }
                onNotification?(.notification(method: "done", params: [
                    "prompt_tokens": promptTokens,
                    "completion_tokens": completionTokens,
                    "total_tokens": promptTokens + completionTokens,
                    "end_status": "success",
                    "stop_reason": finishReason,
                ]))
            } catch is CancellationError {
                onNotification?(.notification(method: "done", params: [
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "end_status": "cancelled",
                ]))
            } catch {
                onNotification?(.notification(method: "error", params: [
                    "message": error.localizedDescription,
                ]))
            }
        }
    }

    public func command(cmd: String, args: [String]) async throws -> Any? {
        guard connected else { throw HarnessTransportError.disconnected }
        switch cmd {
        case "/reset", "/clear":
            conversation = []
            return ["ok": true]
        case "/model":
            if let next = args.first, !next.isEmpty {
                activeModel = next
                return ["active_model": activeModel]
            }
            return ["active_model": activeModel]
        case "/status":
            return [
                "backend": "openai-http",
                "active_model": activeModel,
                "messages": conversation.count,
            ]
        case "/models":
            return [["name": activeModel, "model_id": activeModel, "loaded": true]]
        default:
            return ["ignored": cmd, "reason": "Direct OpenAI SSE backend does not expose z3cli commands"]
        }
    }

    public func request(method: String, params: [String: Any]?) async throws -> Any? {
        if method == "status" || method == "models" {
            return try await command(cmd: "/\(method)", args: [])
        }
        throw HarnessTransportError.unsupported("Direct OpenAI SSE backend does not support JSON-RPC method '\(method)'")
    }

    public func cancelStream() async throws {
        streamTask?.cancel()
    }

    public func shutdownBackend() async throws {
        disconnect()
    }

    public static func parseSSELine(_ rawLine: String) -> ParsedSSEChunk? {
        let trimmed = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.hasPrefix("data:") else { return nil }
        let payload = trimmed.dropFirst(5).trimmingCharacters(in: .whitespacesAndNewlines)
        if payload == "[DONE]" {
            return ParsedSSEChunk(isDone: true)
        }
        guard let data = payload.data(using: .utf8),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else {
            return nil
        }

        let model = json["model"] as? String
        let usage = json["usage"] as? [String: Any]
        let promptTokens = ParsedRPC.intValue(usage?["prompt_tokens"])
        let completionTokens = ParsedRPC.intValue(usage?["completion_tokens"])

        let choices = json["choices"] as? [[String: Any]]
        let first = choices?.first
        let delta = first?["delta"] as? [String: Any]
        let contentDelta = delta?["content"] as? String
        let reasoningDelta = (delta?["reasoning_content"] as? String) ?? (delta?["reasoning"] as? String)
        let finishReason = first?["finish_reason"] as? String

        return ParsedSSEChunk(
            contentDelta: contentDelta,
            reasoningDelta: reasoningDelta,
            model: model,
            promptTokens: promptTokens,
            completionTokens: completionTokens,
            finishReason: finishReason,
            isDone: false
        )
    }
}

#if os(macOS)
private final class StdioProcessHandleBox: @unchecked Sendable {
    var process: Process?
    var stdinHandle: FileHandle?
    var stdoutHandle: FileHandle?
    var stderrHandle: FileHandle?

    func terminateNow() {
        stdoutHandle?.readabilityHandler = nil
        stderrHandle?.readabilityHandler = nil
        stdoutHandle = nil
        stderrHandle = nil

        if let stdin = stdinHandle {
            if let shutdownData = "{\"jsonrpc\":\"2.0\",\"method\":\"shutdown\"}\n".data(using: .utf8) {
                try? stdin.write(contentsOf: shutdownData)
            }
            try? stdin.close()
        }
        stdinHandle = nil

        if let proc = process {
            proc.terminationHandler = nil
            if proc.isRunning {
                proc.terminate()
            }
        }
        process = nil
    }
}

@MainActor
public final class StdioProcessHarnessTransport: HarnessTransport {
    public var isConnected: Bool { handleBox.process?.isRunning == true }
    public var onNotification: ((ParsedRPC) -> Void)?
    public var onStderr: ((String) -> Void)?
    public var onDisconnect: ((String?) -> Void)?

    private let handleBox = StdioProcessHandleBox()
    private var stdoutBuffer = ""
    private var stderrBuffer = ""
    private var nextId = 1
    private var pending: [Int: CheckedContinuation<Any?, Error>] = [:]
    private var manualDisconnect = false

    public init() {}

    deinit {
        handleBox.terminateNow()
    }

    public func connect(profile: HarnessProfile) async throws {
        disconnect()
        manualDisconnect = false

        let exePath = (profile.executablePath as NSString).expandingTildeInPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !exePath.isEmpty else {
            throw HarnessTransportError.invalidProfile("Executable path is empty for \(profile.name)")
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: exePath)
        proc.arguments = profile.arguments

        let cwd = (profile.workingDirectory as NSString).expandingTildeInPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cwd.isEmpty {
            proc.currentDirectoryURL = URL(fileURLWithPath: cwd, isDirectory: true)
        }

        var env = ProcessInfo.processInfo.environment
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let extraPaths = [
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "\(home)/.local/bin",
            "/Users/scawful/src/third_party/asar-repo/build/asar/bin",
        ]
        let existingPath = env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        env["PATH"] = (extraPaths + [existingPath]).joined(separator: ":")
        env["PYTHONUNBUFFERED"] = "1"
        if !cwd.isEmpty && profile.kind == .z3cliStdio {
            let srcDir = (cwd as NSString).appendingPathComponent("src")
            if let existingPythonPath = env["PYTHONPATH"], !existingPythonPath.isEmpty {
                env["PYTHONPATH"] = "\(srcDir):\(existingPythonPath)"
            } else {
                env["PYTHONPATH"] = srcDir
            }
        }
        for (k, v) in profile.environment {
            env[k] = v
        }
        proc.environment = env

        let stdinPipe = Pipe()
        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        proc.standardInput = stdinPipe
        proc.standardOutput = stdoutPipe
        proc.standardError = stderrPipe

        let outHandle = stdoutPipe.fileHandleForReading
        let errHandle = stderrPipe.fileHandleForReading

        outHandle.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.consumeStdoutData(data)
                }
            }
        }

        errHandle.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.consumeStderrData(data)
                }
            }
        }

        proc.terminationHandler = { [weak self] finishedProc in
            let status = finishedProc.terminationStatus
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.handleProcessTerminated(status: status)
                }
            }
        }

        do {
            try proc.run()
        } catch {
            outHandle.readabilityHandler = nil
            errHandle.readabilityHandler = nil
            throw HarnessTransportError.processLaunchFailed(error.localizedDescription)
        }

        handleBox.process = proc
        handleBox.stdinHandle = stdinPipe.fileHandleForWriting
        handleBox.stdoutHandle = outHandle
        handleBox.stderrHandle = errHandle
    }

    public func disconnect() {
        manualDisconnect = true
        handleBox.terminateNow()
        stdoutBuffer = ""
        stderrBuffer = ""
        failAllPending(HarnessTransportError.disconnected)
    }

    public func chat(message: String, model: String?) async throws {
        var params: [String: Any] = ["message": message]
        if let model, !model.isEmpty {
            params["model"] = model
        }
        try notify(method: "chat", params: params)
    }

    public func command(cmd: String, args: [String]) async throws -> Any? {
        try await request(method: "command", params: ["cmd": cmd, "args": args])
    }

    public func request(method: String, params: [String: Any]?) async throws -> Any? {
        guard isConnected else {
            throw HarnessTransportError.disconnected
        }
        let id = nextId
        nextId += 1
        var obj: [String: Any] = ["jsonrpc": "2.0", "id": id, "method": method]
        if let params {
            obj["params"] = params
        }
        return try await withCheckedThrowingContinuation { continuation in
            pending[id] = continuation
            do {
                try writeJSONLine(obj)
            } catch {
                pending.removeValue(forKey: id)
                continuation.resume(throwing: error)
            }
        }
    }

    public func cancelStream() async throws {
        try notify(method: "cancel", params: nil)
    }

    public func shutdownBackend() async throws {
        try? notify(method: "shutdown", params: nil)
        disconnect()
    }

    private func notify(method: String, params: [String: Any]?) throws {
        var obj: [String: Any] = ["jsonrpc": "2.0", "method": method]
        if let params {
            obj["params"] = params
        }
        try writeJSONLine(obj)
    }

    private func writeJSONLine(_ obj: [String: Any]) throws {
        guard isConnected, let stdin = handleBox.stdinHandle else {
            throw HarnessTransportError.disconnected
        }
        let data = try JSONSerialization.data(withJSONObject: obj, options: [])
        guard var lineData = String(data: data, encoding: .utf8)?.data(using: .utf8) else {
            throw BackendClientError.encoding
        }
        lineData.append(0x0A)
        try stdin.write(contentsOf: lineData)
    }

    private func consumeStdoutData(_ data: Data) {
        guard let chunk = String(data: data, encoding: .utf8) else { return }
        stdoutBuffer.append(chunk)
        while let range = stdoutBuffer.range(of: "\n") {
            let line = String(stdoutBuffer[..<range.lowerBound])
            stdoutBuffer.removeSubrange(..<range.upperBound)
            let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { continue }
            guard let parsed = ParsedRPC.parseLine(trimmed) else {
                onStderr?("[stdout non-json] \(trimmed)")
                continue
            }
            switch parsed {
            case let .response(id, result):
                if let cont = pending.removeValue(forKey: id) {
                    cont.resume(returning: result)
                }
            case let .rpcError(id, message):
                if let cont = pending.removeValue(forKey: id) {
                    cont.resume(throwing: BackendClientError.rpcError(message))
                }
            case .notification:
                onNotification?(parsed)
            }
        }
    }

    private func consumeStderrData(_ data: Data) {
        guard let chunk = String(data: data, encoding: .utf8) else { return }
        stderrBuffer.append(chunk)
        while let range = stderrBuffer.range(of: "\n") {
            let line = String(stderrBuffer[..<range.lowerBound])
            stderrBuffer.removeSubrange(..<range.upperBound)
            let trimmed = line.trimmingCharacters(in: .newlines)
            if !trimmed.isEmpty {
                onStderr?(trimmed)
            }
        }
    }

    private func handleProcessTerminated(status: Int32) {
        if !stderrBuffer.isEmpty {
            onStderr?(stderrBuffer)
            stderrBuffer = ""
        }
        handleBox.stdoutHandle?.readabilityHandler = nil
        handleBox.stderrHandle?.readabilityHandler = nil
        handleBox.stdinHandle = nil
        handleBox.stdoutHandle = nil
        handleBox.stderrHandle = nil
        handleBox.process = nil
        failAllPending(HarnessTransportError.disconnected)
        if !manualDisconnect {
            let reason = status == 0 ? "Harness exited cleanly" : "Harness exited with status \(status)"
            onDisconnect?(reason)
        }
    }

    private func failAllPending(_ error: Error) {
        let all = pending.values
        pending.removeAll()
        for cont in all {
            cont.resume(throwing: error)
        }
    }
}
#endif
