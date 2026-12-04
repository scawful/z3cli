#if os(macOS)
import Combine
import Foundation

private final class ManagedLlamaProcessBox: @unchecked Sendable {
    var process: Process?
    var outputHandle: FileHandle?

    func terminateNow() {
        outputHandle?.readabilityHandler = nil
        outputHandle = nil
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
public final class LocalQwenServerManager: ObservableObject {
    public enum ServerState: Equatable, Sendable {
        case stopped
        case starting
        case runningExternal
        case runningManaged
        case error(String)

        public var label: String {
            switch self {
            case .stopped: return "Stopped"
            case .starting: return "Starting…"
            case .runningExternal: return "Running (External)"
            case .runningManaged: return "Running (Managed)"
            case let .error(msg): return "Error: \(msg)"
            }
        }

        public var isRunning: Bool {
            switch self {
            case .runningExternal, .runningManaged: return true
            default: return false
            }
        }
    }

    @Published public private(set) var state: ServerState = .stopped
    @Published public private(set) var lastLogLine: String = ""

    public let port: Int
    public let binaryPath: String
    public let modelPath: String
    public let modelAlias: String

    private let processBox = ManagedLlamaProcessBox()

    public init(
        port: Int = 8080,
        binaryPath: String = "/Users/scawful/tools/llama.cpp-b12973-arm64/llama-b12973/llama-server",
        modelPath: String = "/Users/scawful/models/gguf/base/Qwen4-35B-A3B-Q4_K_M.gguf",
        modelAlias: String = "qwen4-35b-a3b-mac"
    ) {
        self.port = port
        self.binaryPath = binaryPath
        self.modelPath = modelPath
        self.modelAlias = modelAlias
    }

    deinit {
        processBox.terminateNow()
    }

    public func refreshStatus() async {
        let probe = await probeEndpointHealth(urlString: "http://127.0.0.1:\(port)")
        if probe.ok {
            if processBox.process?.isRunning == true {
                state = .runningManaged
            } else {
                state = .runningExternal
            }
        } else if processBox.process?.isRunning == true {
            state = .starting
        } else if case .error = state {
            // Keep explicit startup error until next action.
        } else {
            state = .stopped
        }
    }

    public func startManagedServer() async {
        await refreshStatus()
        if state.isRunning { return }

        guard FileManager.default.isExecutableFile(atPath: binaryPath) else {
            state = .error("llama-server not found at \(binaryPath)")
            return
        }
        guard FileManager.default.fileExists(atPath: modelPath) else {
            state = .error("Model missing at \(modelPath)")
            return
        }

        state = .starting
        lastLogLine = "Launching llama-server on 127.0.0.1:\(port)..."

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: binaryPath)
        proc.arguments = [
            "-m", modelPath,
            "--lazy-mode", "auto",
            "-ngl", "999",
            "-fa", "on",
            "--jinja",
            "--reasoning-format", "deepseek",
            "-c", "16384",
            "--host", "127.0.0.1",
            "--port", "\(port)",
            "--alias", modelAlias,
        ]

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        let readHandle = pipe.fileHandleForReading

        readHandle.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            if let text = String(data: data, encoding: .utf8) {
                let lines = text.split(whereSeparator: \.isNewline).map(String.init)
                if let last = lines.last {
                    DispatchQueue.main.async {
                        MainActor.assumeIsolated {
                            self?.lastLogLine = last
                        }
                    }
                }
            }
        }

        proc.terminationHandler = { [weak self] finished in
            let code = finished.terminationStatus
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    guard let self else { return }
                    self.processBox.outputHandle?.readabilityHandler = nil
                    self.processBox.outputHandle = nil
                    self.processBox.process = nil
                    if case .stopped = self.state {
                        return
                    }
                    self.state = code == 0 ? .stopped : .error("Exited (\(code))")
                }
            }
        }

        do {
            try proc.run()
            processBox.process = proc
            processBox.outputHandle = readHandle
        } catch {
            readHandle.readabilityHandler = nil
            state = .error(error.localizedDescription)
            return
        }

        for _ in 0 ..< 90 {
            if processBox.process?.isRunning != true {
                return
            }
            let probe = await probeEndpointHealth(urlString: "http://127.0.0.1:\(port)")
            if probe.ok {
                state = .runningManaged
                lastLogLine = "Ready at http://127.0.0.1:\(port)/v1"
                return
            }
            try? await Task.sleep(nanoseconds: 1_000_000_000)
        }

        state = .error("Health check timed out after 90s")
    }

    public func stopManagedServer() {
        processBox.terminateNow()
        if case .runningExternal = state {
            return
        }
        state = .stopped
    }
}
#endif
