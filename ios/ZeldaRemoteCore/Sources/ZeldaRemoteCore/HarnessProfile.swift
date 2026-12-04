import Combine
import Foundation

public enum HarnessTransportKind: String, Codable, CaseIterable, Sendable, Identifiable {
    case z3cliStdio = "z3cli_stdio"
    case customJSONRPCStdio = "custom_jsonrpc_stdio"
    case openAICompatibleHTTP = "openai_http"
    case webSocketBridge = "websocket_bridge"

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .z3cliStdio:
            return "z3cli (stdio)"
        case .customJSONRPCStdio:
            return "Custom JSON-RPC CLI"
        case .openAICompatibleHTTP:
            return "OpenAI HTTP (SSE)"
        case .webSocketBridge:
            return "WebSocket Bridge"
        }
    }

    public var usesSubprocess: Bool {
        switch self {
        case .z3cliStdio, .customJSONRPCStdio:
            return true
        case .openAICompatibleHTTP, .webSocketBridge:
            return false
        }
    }
}

public struct HarnessProfile: Codable, Identifiable, Equatable, Sendable {
    public var id: UUID
    public var name: String
    public var notes: String
    public var kind: HarnessTransportKind
    public var executablePath: String
    public var arguments: [String]
    public var workingDirectory: String
    public var environment: [String: String]
    public var endpointURL: String
    public var apiKey: String
    public var modelName: String
    public var isBuiltIn: Bool

    public init(
        id: UUID = UUID(),
        name: String,
        notes: String = "",
        kind: HarnessTransportKind,
        executablePath: String = "",
        arguments: [String] = [],
        workingDirectory: String = "",
        environment: [String: String] = [:],
        endpointURL: String = "",
        apiKey: String = "",
        modelName: String = "",
        isBuiltIn: Bool = false
    ) {
        self.id = id
        self.name = name
        self.notes = notes
        self.kind = kind
        self.executablePath = executablePath
        self.arguments = arguments
        self.workingDirectory = workingDirectory
        self.environment = environment
        self.endpointURL = endpointURL
        self.apiKey = apiKey
        self.modelName = modelName
        self.isBuiltIn = isBuiltIn
    }

    /// Base URL without trailing `/v1` or slash, used by eval scripts expecting `--endpoint http://host:port`.
    public var normalizedEvalEndpoint: String {
        var trimmed = endpointURL.trimmingCharacters(in: .whitespacesAndNewlines)
        while trimmed.hasSuffix("/") {
            trimmed.removeLast()
        }
        if trimmed.hasSuffix("/v1") {
            trimmed = String(trimmed.dropLast(3))
        }
        while trimmed.hasSuffix("/") {
            trimmed.removeLast()
        }
        return trimmed.isEmpty ? "http://127.0.0.1:8080" : trimmed
    }

    /// OpenAI API base URL ending with `/v1`.
    public var openAIBaseURLString: String {
        let base = normalizedEvalEndpoint
        return "\(base)/v1"
    }

    public static func builtInDefaults() -> [HarnessProfile] {
        [
            HarnessProfile(
                id: UUID(uuidString: "11111111-0000-4000-8000-000000000001")!,
                name: "z3cli · Qwen4 Coordinator (Mac M5)",
                notes: "Local z3cli stdio harness routed to Qwen4-35B-A3B on M5 Mac llama-server (port 8080) in orchestrator mode.",
                kind: .z3cliStdio,
                executablePath: StudioPaths.pythonExecutable,
                arguments: [
                    "-m", "z3cli", "--serve",
                    "--backend", "llamacpp",
                    "--llamacpp-node", "qwen4-mac-local",
                    "--mode", "orchestrator",
                    "--tools",
                    "--no-auto-start-server",
                    "--no-auto-load",
                ],
                workingDirectory: StudioPaths.repoRoot,
                environment: [:],
                endpointURL: "http://127.0.0.1:8080/v1",
                apiKey: "",
                modelName: "qwen4-35b-a3b-mac",
                isBuiltIn: true
            ),
            HarnessProfile(
                id: UUID(uuidString: "11111111-0000-4000-8000-000000000002")!,
                name: "z3cli · Somaria-27B Specialist (MM)",
                notes: "z3cli stdio harness wired to oracle-mythic (Somaria-27B) with full MCP tools.",
                kind: .z3cliStdio,
                executablePath: StudioPaths.pythonExecutable,
                arguments: [
                    "-m", "z3cli", "--serve",
                    "--backend", "studio",
                    "--model", "oracle-mythic",
                    "--tools",
                ],
                workingDirectory: StudioPaths.repoRoot,
                environment: [:],
                endpointURL: "http://127.0.0.1:1234/v1",
                apiKey: "",
                modelName: "oracle-mythic",
                isBuiltIn: true
            ),
            HarnessProfile(
                id: UUID(uuidString: "11111111-0000-4000-8000-000000000003")!,
                name: "Raw llama.cpp · Direct OpenAI SSE",
                notes: "Bypass z3cli prompts/tools and stream directly from llama-server /v1/chat/completions for clean A/B eval comparisons.",
                kind: .openAICompatibleHTTP,
                executablePath: "",
                arguments: [],
                workingDirectory: "",
                environment: [:],
                endpointURL: "http://127.0.0.1:8080/v1",
                apiKey: "",
                modelName: "qwen4-35b-a3b-mac",
                isBuiltIn: true
            ),
            HarnessProfile(
                id: UUID(uuidString: "11111111-0000-4000-8000-000000000005")!,
                name: "Hybrid · Claude planner + Oracle specialists",
                notes: "Hybrid mode: Claude Sonnet plans and reviews; ASM and domain turns go to local Oracle specialists (see `ZRTaskRouter` rules in src/core/task_router.py).",
                kind: .z3cliStdio,
                executablePath: StudioPaths.pythonExecutable,
                arguments: [
                    "-m", "z3cli", "--serve",
                    "--backend", "studio",
                    "--mode", "hybrid",
                    "--orchestrator", "claude-sonnet",
                    "--tools",
                ],
                workingDirectory: StudioPaths.repoRoot,
                environment: [:],
                endpointURL: "",
                apiKey: "",
                modelName: "claude-sonnet",
                isBuiltIn: true
            ),
            HarnessProfile(
                id: UUID(uuidString: "11111111-0000-4000-8000-000000000006")!,
                name: "Hybrid · GPT planner + Oracle specialists",
                notes: "Hybrid mode with an OpenAI planner (gpt-4o lane). Planning and review go to the frontier; ASM and domain turns go to local Oracle specialists.",
                kind: .z3cliStdio,
                executablePath: StudioPaths.pythonExecutable,
                arguments: [
                    "-m", "z3cli", "--serve",
                    "--backend", "studio",
                    "--mode", "hybrid",
                    "--orchestrator", "gpt-4o",
                    "--tools",
                ],
                workingDirectory: StudioPaths.repoRoot,
                environment: [:],
                endpointURL: "",
                apiKey: "",
                modelName: "gpt-4o",
                isBuiltIn: true
            ),
            HarnessProfile(
                id: UUID(uuidString: "11111111-0000-4000-8000-000000000004")!,
                name: "z3cli · WebSocket Bridge",
                notes: "Connect over Tailscale/localhost WebSocket bridge (`z3cli --bridge`).",
                kind: .webSocketBridge,
                executablePath: "",
                arguments: [],
                workingDirectory: "",
                environment: [:],
                endpointURL: BridgeConnectionDefaults.loadURL(),
                apiKey: BridgeConnectionDefaults.loadToken(),
                modelName: "oracle-orchestrator",
                isBuiltIn: true
            ),
        ]
    }
}

@MainActor
public final class HarnessProfileStore: ObservableObject {
    @Published public private(set) var profiles: [HarnessProfile]
    @Published public var selectedProfileID: UUID

    private let storageURL: URL

    public init(storageURL: URL? = nil) {
        let resolvedURL = storageURL ?? Self.defaultStorageURL()
        self.storageURL = resolvedURL
        let loaded = Self.loadFromDisk(url: resolvedURL)
        if loaded.isEmpty {
            let defaults = HarnessProfile.builtInDefaults()
            self.profiles = defaults
            self.selectedProfileID = defaults[0].id
            saveToDisk()
        } else {
            self.profiles = Self.mergingNewBuiltIns(into: loaded)
            self.selectedProfileID = loaded[0].id
            if self.profiles.count != loaded.count {
                saveToDisk()
            }
        }
        UserDefaults.standard.set(Self.builtInSeedVersion, forKey: Self.builtInSeedVersionKey)
    }

    /// Bumped when built-in profiles are added. Saved lists get the new built-ins once, so a
    /// profile the user later deletes does not come back on every launch.
    static let builtInSeedVersion = 2
    static let builtInSeedVersionKey = "z3studio.harnessProfiles.builtInSeedVersion"

    static func mergingNewBuiltIns(into loaded: [HarnessProfile], defaults: [HarnessProfile] = HarnessProfile.builtInDefaults()) -> [HarnessProfile] {
        let seeded = UserDefaults.standard.integer(forKey: builtInSeedVersionKey)
        guard seeded < builtInSeedVersion else { return loaded }
        let known = Set(loaded.map(\.id))
        return loaded + defaults.filter { !known.contains($0.id) }
    }

    public var selectedProfile: HarnessProfile? {
        profiles.first { $0.id == selectedProfileID } ?? profiles.first
    }

    public func select(_ id: UUID) {
        if profiles.contains(where: { $0.id == id }) {
            selectedProfileID = id
        }
    }

    public func upsert(_ profile: HarnessProfile) {
        if let idx = profiles.firstIndex(where: { $0.id == profile.id }) {
            profiles[idx] = profile
        } else {
            profiles.append(profile)
        }
        selectedProfileID = profile.id
        saveToDisk()
    }

    @discardableResult
    public func duplicate(_ profile: HarnessProfile) -> HarnessProfile {
        var copy = profile
        copy.id = UUID()
        copy.name = "\(profile.name) Copy"
        copy.isBuiltIn = false
        profiles.append(copy)
        selectedProfileID = copy.id
        saveToDisk()
        return copy
    }

    public func delete(id: UUID) {
        guard profiles.count > 1 else { return }
        profiles.removeAll { $0.id == id }
        if !profiles.contains(where: { $0.id == selectedProfileID }), let first = profiles.first {
            selectedProfileID = first.id
        }
        saveToDisk()
    }

    public func resetBuiltIns() {
        let custom = profiles.filter { !$0.isBuiltIn }
        let defaults = HarnessProfile.builtInDefaults()
        profiles = defaults + custom
        if !profiles.contains(where: { $0.id == selectedProfileID }), let first = profiles.first {
            selectedProfileID = first.id
        }
        saveToDisk()
    }

    public static func defaultStorageURL() -> URL {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: StudioPaths.homeDirectory, isDirectory: true).appendingPathComponent("Library/Application Support", isDirectory: true)
        return appSupport
            .appendingPathComponent("Z3Studio", isDirectory: true)
            .appendingPathComponent("harness_profiles.json", isDirectory: false)
    }

    private static func loadFromDisk(url: URL) -> [HarnessProfile] {
        guard let data = try? Data(contentsOf: url) else { return [] }
        let decoded = (try? JSONDecoder().decode([HarnessProfile].self, from: data)) ?? []
        return decoded.map { $0.migratingLegacyPaths() }
    }

    private func saveToDisk() {
        do {
            try FileManager.default.createDirectory(
                at: storageURL.deletingLastPathComponent(),
                withIntermediateDirectories: true
            )
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            let data = try encoder.encode(profiles)
            try data.write(to: storageURL, options: .atomic)
        } catch {
            // Non-fatal persistence failure.
        }
    }
}

extension HarnessProfile {
    /// Rewrites built-in profile paths that an earlier build hardcoded to the author's checkout.
    public func migratingLegacyPaths() -> HarnessProfile {
        guard isBuiltIn else { return self }
        var copy = self
        let legacy = StudioPaths.legacyRepoRoot
        let repo = StudioPaths.repoRoot
        func rewrite(_ path: String) -> String {
            guard path.hasPrefix(legacy) else { return path }
            return repo + path.dropFirst(legacy.count)
        }
        copy.executablePath = rewrite(executablePath)
        copy.workingDirectory = rewrite(workingDirectory)
        copy.arguments = arguments.map(rewrite)
        return copy
    }
}
