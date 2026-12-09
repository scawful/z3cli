import AppKit
import SwiftUI
import ZeldaRemoteCore

enum WorkspaceSection: String, CaseIterable, Identifiable {
    case chat
    case tasks
    case evals
    case logs

    var id: String { rawValue }

    var title: String {
        switch self {
        case .chat: return "Chat"
        case .tasks: return "Task Lanes"
        case .evals: return "Eval Lab"
        case .logs: return "Diagnostics"
        }
    }

    var systemImage: String {
        switch self {
        case .chat: return "bubble.left.and.text.bubble.right.fill"
        case .tasks: return "list.bullet.rectangle.portrait.fill"
        case .evals: return "checkmark.seal.fill"
        case .logs: return "terminal.fill"
        }
    }
}

struct MainWorkspaceView: View {
    @Binding var themeNameRaw: String
    @ObservedObject var profileStore: HarnessProfileStore
    @ObservedObject var sessions: StudioSessionStore
    /// The active tab's backend. Passed separately so this view observes it directly.
    @ObservedObject var backendStore: BackendStore
    @ObservedObject var evalStore: EvalRunnerStore
    @ObservedObject var taskLaneStore: ZRTaskLaneStore
    @ObservedObject var localServer: LocalQwenServerManager
    @Binding var selectedSection: WorkspaceSection
    @Binding var showInspector: Bool
    @Binding var showCommandPalette: Bool

    @Environment(\.studioTheme) private var theme
    @State private var editingProfile: HarnessProfile?
    @State private var isCreatingProfile = false
    @State private var showRecentChats = true
    @State private var recentChatsFilter = ""
    @State private var recentSessions: [LocalSessionSummary] = []
    @State private var copiedSessionID: String?
    @State private var showWorkspaceBrowser = false
    @State private var showLocalRuntime = false
    @State private var pendingTaskRun: ZRTaskLaneItem?
    @State private var pendingTaskQueue: ZRTaskLaneItem?

    private struct LocalSessionSummary: Identifiable, Equatable {
        let id: String
        let title: String
        let modified: Date
        let sizeKB: Int
    }

    var body: some View {
        NavigationSplitView {
            sidebarView
                .navigationSplitViewColumnWidth(min: 220, ideal: 256, max: 320)
        } detail: {
            detailView
                .background(theme.canvas)
        }
        .tint(theme.primary)
        .inspector(isPresented: $showInspector) {
            InspectorPaneView(backendStore: backendStore, localServer: localServer)
                .inspectorColumnWidth(min: 270, ideal: 310, max: 390)
        }
        .sheet(isPresented: $showCommandPalette) {
            CommandPaletteView(commands: paletteCommands) {
                showCommandPalette = false
            }
            .environment(\.studioTheme, theme)
        }
        .sheet(item: $editingProfile) { profile in
            HarnessProfileEditorSheet(
                profile: profile,
                isNew: isCreatingProfile
            ) { saved in
                profileStore.upsert(saved)
                isCreatingProfile = false
                if backendStore.activeProfile?.id == saved.id {
                    Task { await backendStore.connect(profile: saved) }
                }
            } onCancel: {
                isCreatingProfile = false
            }
            .environment(\.studioTheme, theme)
        }
        .sheet(isPresented: Binding(
            get: { backendStore.pendingReview != nil },
            set: { presented in
                if !presented, backendStore.pendingReview != nil {
                    Task { try? await backendStore.rejectReview() }
                }
            }
        )) {
            if let review = backendStore.pendingReview {
                WriteReviewSheet(review: review, store: backendStore)
                    .environment(\.studioTheme, theme)
            }
        }
        .toolbar {
            ToolbarItemGroup(placement: .navigation) {
                activeStatusPill
            }
            ToolbarItemGroup(placement: .primaryAction) {
                Button {
                    Task { try? await backendStore.newSession() }
                } label: {
                    Label("New Chat", systemImage: "square.and.pencil")
                }
                .disabled(backendStore.messages.isEmpty && backendStore.subagentRuns.isEmpty)
                .help("New Chat Session (⌘N)")

                if let selected = profileStore.selectedProfile {
                    let isLive = backendStore.connectionState.isActive
                    if isLive {
                        Button {
                            Task { await backendStore.restartActiveHarness() }
                        } label: {
                            Label("Restart", systemImage: "arrow.clockwise")
                        }
                        .help("Restart Active Harness (⌘R)")

                        Button {
                            backendStore.disconnect()
                        } label: {
                            Label("Disconnect", systemImage: "eject.fill")
                        }
                        .help("Disconnect Harness")
                    } else {
                        Button {
                            Task { await backendStore.connect(profile: selected) }
                        } label: {
                            Label("Connect", systemImage: "bolt.fill")
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(theme.primary)
                        .foregroundStyle(Color.black)
                    }
                }

                Button {
                    showInspector.toggle()
                } label: {
                    Label("Inspector", systemImage: "sidebar.right")
                }
                .help("Toggle Runtime Inspector (⌘⌥I)")
            }
        }
    }

    // MARK: - Sidebar

    private var sidebarView: some View {
        VStack(spacing: 0) {
            brandHeader
            Divider().overlay(theme.border)

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    navSection
                    harnessProfilesSection

                    DisclosureGroup(isExpanded: $showRecentChats) {
                        recentChatsSection
                            .padding(.top, 6)
                    } label: {
                        HStack(spacing: 6) {
                            Text("RECENT CHATS")
                                .font(.system(size: 10, weight: .bold, design: .rounded))
                                .foregroundStyle(theme.textMuted)
                            Spacer()
                            Button {
                                reloadRecentSessions()
                            } label: {
                                Image(systemName: "arrow.clockwise")
                                    .font(.system(size: 10))
                                    .foregroundStyle(theme.textMuted)
                            }
                            .buttonStyle(.plain)
                            .help("Refresh Chat History")
                        }
                    }

                    DisclosureGroup(isExpanded: $showWorkspaceBrowser) {
                        workspaceSection
                            .padding(.top, 6)
                    } label: {
                        Text("ORACLE WORKSPACE")
                            .font(.system(size: 10, weight: .bold, design: .rounded))
                            .foregroundStyle(theme.textMuted)
                    }

                    DisclosureGroup(isExpanded: $showLocalRuntime) {
                        localRuntimeCard
                            .padding(.top, 6)
                    } label: {
                        HStack(spacing: 6) {
                            Text("LOCAL M5 RUNTIME")
                                .font(.system(size: 10, weight: .bold, design: .rounded))
                                .foregroundStyle(theme.textMuted)
                            StatusDot(color: runtimeColor, size: 6)
                        }
                    }
                }
                .padding(12)
            }
            .onAppear { reloadRecentSessions() }
            .onChange(of: backendStore.messages.count) { _, _ in
                reloadRecentSessions()
            }
        }
        .background(theme.sidebar)
    }

    private var brandHeader: some View {
        HStack(spacing: 10) {
            ZStack {
                RoundedRectangle(cornerRadius: 8)
                    .fill(theme.primary.opacity(0.14))
                    .frame(width: 30, height: 30)
                TriforceEmblem(size: 16, color: theme.primary)
            }
            VStack(alignment: .leading, spacing: 1) {
                Text("Z3Studio")
                    .font(.system(size: 14, weight: .bold, design: .rounded))
                    .foregroundStyle(theme.textPrimary)
                Text("Oracle Harness")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(theme.textMuted)
            }
            Spacer()
            themeDots
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
    }

    private var themeDots: some View {
        HStack(spacing: 5) {
            ForEach(Z3ThemeName.allCases) { option in
                let p = option.palette
                let selected = themeNameRaw == option.rawValue
                Button {
                    themeNameRaw = option.rawValue
                } label: {
                    Circle()
                        .fill(p.primary)
                        .frame(width: 10, height: 10)
                        .overlay(
                            Circle()
                                .stroke(Color.white, lineWidth: selected ? 1.5 : 0)
                                .padding(-2)
                        )
                }
                .buttonStyle(.plain)
                .help("\(option.displayName) Palette")
            }
        }
    }

    private var navSection: some View {
        VStack(spacing: 4) {
            ForEach(WorkspaceSection.allCases) { section in
                let isSelected = selectedSection == section
                Button {
                    selectedSection = section
                } label: {
                    HStack(spacing: 10) {
                        Image(systemName: section.systemImage)
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(isSelected ? theme.primary : theme.textSecondary)
                            .frame(width: 18)
                        Text(section.title)
                            .font(.system(size: 13, weight: isSelected ? .semibold : .medium))
                            .foregroundStyle(isSelected ? theme.textPrimary : theme.textSecondary)
                        Spacer()
                        if section == .logs && !backendStore.stderrLog.isEmpty {
                            Text("\(backendStore.stderrLog.count)")
                                .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1.5)
                                .foregroundStyle(theme.warning)
                                .background(theme.warning.opacity(0.14), in: Capsule())
                        }
                        if section == .evals && evalStore.isRunning {
                            ProgressView().controlSize(.mini)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 7)
                    .background(
                        isSelected ? theme.surfaceElevated : Color.clear,
                        in: RoundedRectangle(cornerRadius: 8)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 8)
                            .stroke(isSelected ? theme.borderStrong : Color.clear, lineWidth: 1)
                    )
                }
                .buttonStyle(.plain)
            }
        }
    }

    private var recentChatsSection: some View {
        let query = recentChatsFilter.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filtered = query.isEmpty
            ? recentSessions
            : recentSessions.filter {
                $0.title.lowercased().contains(query) || $0.id.lowercased().contains(query)
            }
        return VStack(alignment: .leading, spacing: 6) {
            TextField("Filter chats or ID…", text: $recentChatsFilter)
                .textFieldStyle(.roundedBorder)
                .controlSize(.small)
                .font(.system(size: 11))

            if filtered.isEmpty {
                Text("No saved sessions yet")
                    .font(.system(size: 11))
                    .foregroundStyle(theme.textMuted)
                    .padding(.vertical, 4)
            } else {
                VStack(spacing: 4) {
                    ForEach(filtered.prefix(10)) { item in
                        HStack(spacing: 6) {
                            Button {
                                Task {
                                    if !backendStore.connectionState.isLive,
                                       let selected = profileStore.selectedProfile
                                    {
                                        await backendStore.connect(profile: selected)
                                    }
                                    _ = try? await backendStore.sendCommand(cmd: "/resume", args: [item.id])
                                    selectedSection = .chat
                                }
                            } label: {
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(item.title)
                                        .font(.system(size: 11.5, weight: .medium))
                                        .foregroundStyle(theme.textPrimary)
                                        .lineLimit(1)
                                    Text("\(item.sizeKB) KB · \(item.modified.formatted(date: .abbreviated, time: .shortened))")
                                        .font(.system(size: 9.5, design: .monospaced))
                                        .foregroundStyle(theme.textMuted)
                                        .lineLimit(1)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            .buttonStyle(.plain)
                            .help("Resume session \(item.id)")

                            Button {
                                NSPasteboard.general.clearContents()
                                NSPasteboard.general.setString(item.id, forType: .string)
                                copiedSessionID = item.id
                                DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                                    if copiedSessionID == item.id { copiedSessionID = nil }
                                }
                            } label: {
                                Image(systemName: copiedSessionID == item.id ? "checkmark" : "doc.on.doc")
                                    .font(.system(size: 10.5))
                                    .foregroundStyle(copiedSessionID == item.id ? theme.success : theme.textMuted)
                                    .frame(width: 22, height: 22)
                                    .background(Color.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 5))
                            }
                            .buttonStyle(.plain)
                            .help("Copy Chat ID: \(item.id)")
                        }
                        .padding(.horizontal, 8)
                        .padding(.vertical, 5)
                        .background(theme.surface, in: RoundedRectangle(cornerRadius: 7))
                        .overlay(RoundedRectangle(cornerRadius: 7).stroke(theme.border, lineWidth: 1))
                    }
                }
            }
        }
    }

    private func reloadRecentSessions() {
        let dir = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".local/share/z3cli/sessions", isDirectory: true)
        guard let urls = try? FileManager.default.contentsOfDirectory(
            at: dir,
            includingPropertiesForKeys: [.contentModificationDateKey, .fileSizeKey],
            options: [.skipsHiddenFiles]
        ) else {
            recentSessions = []
            return
        }
        let items: [LocalSessionSummary] = urls
            .filter { $0.pathExtension == "jsonl" }
            .compactMap { url in
                let vals = try? url.resourceValues(forKeys: [.contentModificationDateKey, .fileSizeKey])
                let mod = vals?.contentModificationDate ?? .distantPast
                let kb = max(1, (vals?.fileSize ?? 0) / 1024)
                let stem = url.deletingPathExtension().lastPathComponent
                let parts = stem.split(separator: "_", maxSplits: 3, omittingEmptySubsequences: false)
                let rawSlug = parts.count >= 4 ? String(parts[3]) : stem
                let cleanTitle = rawSlug
                    .replacingOccurrences(of: "-", with: " ")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                return LocalSessionSummary(
                    id: stem,
                    title: cleanTitle.isEmpty ? stem : cleanTitle.prefix(1).uppercased() + cleanTitle.dropFirst(),
                    modified: mod,
                    sizeKB: kb
                )
            }
            .sorted { $0.modified > $1.modified }
        recentSessions = Array(items.prefix(25))
    }

    private var workspaceSection: some View {
        ScrollView {
            WorkspaceBrowserView(
                root: URL(fileURLWithPath: StudioPaths.oracleWorkspace, isDirectory: true),
                onInsert: { text in sessions.insertIntoComposer(text) }
            )
            .padding(10)
        }
        .frame(height: 240)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .stroke(theme.border, lineWidth: 1)
        )
    }

    private var localRuntimeCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Text("LOCAL M5 RUNTIME")
                    .font(.system(size: 10, weight: .bold, design: .rounded))
                    .foregroundStyle(theme.textMuted)
                Spacer()
                Button {
                    Task { await localServer.refreshStatus() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 10.5))
                        .foregroundStyle(theme.textSecondary)
                }
                .buttonStyle(.plain)
                .help("Check http://127.0.0.1:8080/health")
            }

            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    StatusDot(
                        color: runtimeColor,
                        pulsing: localServer.state == .starting,
                        size: 7
                    )
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Qwen4-35B-A3B")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(theme.textPrimary)
                        Text("\(localServer.state.label) · :\(localServer.port)")
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(theme.textSecondary)
                    }
                    Spacer()
                }

                if case .stopped = localServer.state {
                    Button {
                        Task { await localServer.startManagedServer() }
                    } label: {
                        Label("Start llama-server", systemImage: "play.fill")
                            .font(.system(size: 11.5, weight: .semibold))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .tint(theme.primary)
                } else if case .runningManaged = localServer.state {
                    Button(role: .destructive) {
                        localServer.stopManagedServer()
                    } label: {
                        Label("Stop Managed Server", systemImage: "stop.fill")
                            .font(.system(size: 11.5, weight: .medium))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                } else if case .error = localServer.state {
                    Button {
                        Task { await localServer.startManagedServer() }
                    } label: {
                        Label("Retry Start", systemImage: "arrow.clockwise")
                            .font(.system(size: 11.5, weight: .semibold))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                }
            }
            .padding(10)
            .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
            .overlay(
                RoundedRectangle(cornerRadius: 10)
                    .stroke(theme.border, lineWidth: 1)
            )
        }
    }

    private var harnessProfilesSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("HARNESSES")
                    .font(.system(size: 10, weight: .bold, design: .rounded))
                    .foregroundStyle(theme.textMuted)
                Spacer()
                Button {
                    isCreatingProfile = true
                    editingProfile = HarnessProfile(
                        name: "Custom z3cli Harness",
                        kind: .customJSONRPCStdio,
                        executablePath: StudioPaths.pythonExecutable,
                        arguments: ["-m", "z3cli", "--serve", "--no-auto-start-server"],
                        workingDirectory: StudioPaths.repoRoot,
                        endpointURL: "http://127.0.0.1:8080/v1",
                        modelName: "qwen4-35b-a3b-mac"
                    )
                } label: {
                    Image(systemName: "plus.circle.fill")
                        .font(.system(size: 13))
                        .foregroundStyle(theme.primary)
                }
                .buttonStyle(.plain)
                .help("Add Custom Harness Profile")
            }

            VStack(spacing: 6) {
                ForEach(profileStore.profiles) { profile in
                    SidebarHarnessCard(
                        profile: profile,
                        isSelected: profileStore.selectedProfileID == profile.id,
                        isActive: backendStore.activeProfile?.id == profile.id,
                        connectionState: backendStore.connectionState,
                        onSelect: { profileStore.select(profile.id) },
                        onConnectToggle: {
                            profileStore.select(profile.id)
                            if backendStore.activeProfile?.id == profile.id
                                && (backendStore.connectionState.isLive)
                            {
                                backendStore.disconnect()
                            } else {
                                Task { await backendStore.connect(profile: profile) }
                            }
                        },
                        onEdit: {
                            isCreatingProfile = false
                            editingProfile = profile
                        },
                        onDuplicate: {
                            let copy = profileStore.duplicate(profile)
                            isCreatingProfile = false
                            editingProfile = copy
                        },
                        onDelete: {
                            profileStore.delete(id: profile.id)
                        },
                        canDelete: profileStore.profiles.count > 1
                    )
                }
            }

            Button("Reset Built-In Harnesses") {
                profileStore.resetBuiltIns()
            }
            .buttonStyle(.plain)
            .font(.system(size: 11))
            .foregroundStyle(theme.textMuted)
            .padding(.top, 2)
        }
    }

    @ViewBuilder
    private var detailView: some View {
        switch selectedSection {
        case .chat:
            VStack(spacing: 0) {
                SessionTabBar(sessions: sessions)
                ChatWorkspaceView(
                    profileStore: profileStore,
                    backendStore: backendStore,
                    sessions: sessions,
                    taskLaneStore: taskLaneStore,
                    pendingTaskRun: $pendingTaskRun,
                    pendingTaskQueue: $pendingTaskQueue
                )
            }
        case .tasks:
            TaskLanesView(
                taskStore: taskLaneStore,
                onRunTask: { task in
                    pendingTaskRun = task
                    selectedSection = .chat
                },
                onQueueTask: { task in
                    pendingTaskQueue = task
                    selectedSection = .chat
                },
                onResumeSession: { sid in
                    Task {
                        if !backendStore.connectionState.isLive,
                           let selected = profileStore.selectedProfile
                        {
                            await backendStore.connect(profile: selected)
                        }
                        _ = try? await backendStore.sendCommand(cmd: "/resume", args: [sid])
                        selectedSection = .chat
                    }
                }
            )
        case .evals:
            EvalRunnerView(
                profileStore: profileStore,
                evalStore: evalStore
            )
        case .logs:
            LogConsoleView(backendStore: backendStore)
        }
    }

    // MARK: - Command palette

    private var paletteCommands: [PaletteCommand] {
        var commands: [PaletteCommand] = [
            PaletteCommand(id: "go-chat", title: "Go to Chat", subtitle: "Workspace section", symbol: "bubble.left.and.text.bubble.right", shortcut: "⌘1") {
                selectedSection = .chat
            },
            PaletteCommand(id: "go-evals", title: "Go to Eval Lab", subtitle: "Workspace section", symbol: "checkmark.seal", shortcut: "⌘2") {
                selectedSection = .evals
            },
            PaletteCommand(id: "go-logs", title: "Go to Diagnostics", subtitle: "Stderr and runtime log", symbol: "terminal", shortcut: "⌘3") {
                selectedSection = .logs
            },
            PaletteCommand(id: "tab-new", title: "New Tab", subtitle: "Open another chat session", symbol: "plus.rectangle.on.rectangle", shortcut: "⌘T") {
                selectedSection = .chat
                sessions.addTab()
            },
            PaletteCommand(id: "tab-close", title: "Close Tab", subtitle: "Disconnects this tab's harness", symbol: "xmark.rectangle", shortcut: "⌥⌘W") {
                sessions.closeActiveTab()
            },
            PaletteCommand(id: "tab-next", title: "Next Tab", symbol: "arrow.right.square", shortcut: "⇧⌘]") {
                sessions.activateNext()
            },
            PaletteCommand(id: "chat-new", title: "New Chat", subtitle: "Reset this tab's session", symbol: "square.and.pencil", shortcut: "⌘N") {
                Task { try? await backendStore.newSession() }
            },
            PaletteCommand(id: "harness-restart", title: "Restart Active Harness", subtitle: backendStore.activeProfile?.name, symbol: "arrow.clockwise", shortcut: "⌘R") {
                Task { await backendStore.restartActiveHarness() }
            },
            PaletteCommand(id: "inspector", title: "Toggle Inspector", symbol: "sidebar.right", shortcut: "⌥⌘I") {
                showInspector.toggle()
            },
        ]

        if backendStore.connectionState.isActive {
            commands.append(PaletteCommand(id: "harness-disconnect", title: "Disconnect Harness", subtitle: "This tab", symbol: "eject") {
                backendStore.disconnect()
            })
        } else if let selected = profileStore.selectedProfile {
            commands.append(PaletteCommand(id: "harness-connect", title: "Connect Harness", subtitle: selected.name, symbol: "bolt.fill") {
                Task { await backendStore.connect(profile: selected) }
            })
        }

        for mode in ZRPermissionMode.allCases {
            commands.append(PaletteCommand(
                id: "permission-\(mode.rawValue)",
                title: "Permission mode: \(mode.title)",
                subtitle: mode.detail,
                symbol: mode.symbol
            ) {
                Task { try? await backendStore.setPermissionMode(mode) }
            })
        }

        for profile in profileStore.profiles where profile.id != profileStore.selectedProfileID {
            commands.append(PaletteCommand(
                id: "profile-\(profile.id.uuidString)",
                title: "Select profile: \(profile.name)",
                subtitle: "Used by Connect",
                symbol: "slider.horizontal.3"
            ) {
                profileStore.select(profile.id)
            })
        }
        return commands
    }

    private var activeStatusPill: some View {
        HStack(spacing: 8) {
            StatusDot(
                color: statusColor(isActive: backendStore.activeProfile != nil),
                pulsing: backendStore.connectionState == .connecting || backendStore.isStreaming,
                size: 7.5
            )
            Text(backendStore.activeProfile?.name ?? "No Harness Connected")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(theme.textPrimary)
            if let cfg = backendStore.config {
                Text("·")
                    .foregroundStyle(theme.textMuted)
                Text(cfg.activeModel)
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(theme.tint(forModel: cfg.activeModel))
                Text("· \(cfg.mode)")
                    .font(.system(size: 11))
                    .foregroundStyle(theme.textSecondary)
            }
            if let tokS = backendStore.lastTurnTokensPerSec {
                StudioBadge(text: String(format: "%.1f tok/s", tokS), color: theme.accent)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .background(theme.surfaceElevated, in: Capsule())
        .overlay(Capsule().stroke(theme.border, lineWidth: 1))
    }

    private var runtimeColor: Color {
        switch localServer.state {
        case .runningManaged, .runningExternal: return theme.success
        case .starting: return theme.warning
        case .error: return theme.danger
        case .stopped: return theme.textMuted
        }
    }

    private func statusColor(isActive: Bool) -> Color {
        guard isActive else { return theme.textMuted }
        switch backendStore.connectionState {
        case .ready, .connected: return theme.success
        case .connecting: return theme.warning
        case .error: return theme.danger
        case .disconnected: return theme.textMuted
        }
    }
}

private struct SidebarHarnessCard: View {
    let profile: HarnessProfile
    let isSelected: Bool
    let isActive: Bool
    let connectionState: ZRConnectionState
    let onSelect: () -> Void
    let onConnectToggle: () -> Void
    let onEdit: () -> Void
    let onDuplicate: () -> Void
    let onDelete: () -> Void
    let canDelete: Bool

    @Environment(\.studioTheme) private var theme
    @State private var isHovering = false

    private var isLive: Bool {
        isActive && connectionState.isActive
    }

    private var dotColor: Color {
        guard isActive else { return theme.textMuted.opacity(0.6) }
        switch connectionState {
        case .ready, .connected: return theme.success
        case .connecting: return theme.warning
        case .error: return theme.danger
        case .disconnected: return theme.textMuted.opacity(0.6)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 7) {
                StatusDot(
                    color: dotColor,
                    pulsing: isActive && connectionState == .connecting,
                    size: 7
                )
                Text(profile.name)
                    .font(.system(size: 12, weight: isSelected || isActive ? .semibold : .medium))
                    .foregroundStyle(theme.textPrimary)
                    .lineLimit(2)
                Spacer(minLength: 4)
                if isHovering || isSelected || isLive {
                    HStack(spacing: 4) {
                        Button(action: onConnectToggle) {
                            Image(systemName: isLive ? "eject.fill" : "bolt.fill")
                                .font(.system(size: 10))
                                .foregroundStyle(isLive ? theme.warning : theme.primary)
                                .frame(width: 20, height: 20)
                                .background(Color.white.opacity(0.06), in: Circle())
                        }
                        .buttonStyle(.plain)
                        .help(isLive ? "Disconnect" : "Connect Harness")

                        Button(action: onEdit) {
                            Image(systemName: "slider.horizontal.3")
                                .font(.system(size: 10))
                                .foregroundStyle(theme.textSecondary)
                                .frame(width: 20, height: 20)
                                .background(Color.white.opacity(0.06), in: Circle())
                        }
                        .buttonStyle(.plain)
                        .help("Edit Harness")
                    }
                }
            }

            HStack(spacing: 6) {
                Text(profile.kind.displayName)
                    .font(.system(size: 10, weight: .medium))
                    .padding(.horizontal, 6)
                    .padding(.vertical, 1.5)
                    .foregroundStyle(theme.textSecondary)
                    .background(Color.white.opacity(0.06), in: Capsule())

                if !profile.modelName.isEmpty {
                    Text(profile.modelName)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(theme.tint(forModel: profile.modelName))
                        .lineLimit(1)
                }
            }
        }
        .padding(9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            isActive
                ? theme.surfaceElevated
                : (isSelected ? theme.surface : Color.white.opacity(0.025)),
            in: RoundedRectangle(cornerRadius: 10)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .stroke(
                    isActive ? theme.primary.opacity(0.55) : (isSelected ? theme.borderStrong : theme.border),
                    lineWidth: 1
                )
        )
        .contentShape(Rectangle())
        .onHover { hovering in
            isHovering = hovering
        }
        .onTapGesture {
            onSelect()
        }
        .contextMenu {
            Button(isLive ? "Disconnect" : "Connect Now", action: onConnectToggle)
            Button("Edit Profile...", action: onEdit)
            Button("Duplicate", action: onDuplicate)
            if canDelete {
                Divider()
                Button("Delete", role: .destructive, action: onDelete)
            }
        }
    }
}

struct LogConsoleView: View {
    @ObservedObject var backendStore: BackendStore
    @Environment(\.studioTheme) private var theme
    @State private var filterText = ""

    private var filteredLines: [String] {
        let needle = filterText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !needle.isEmpty else { return backendStore.stderrLog }
        return backendStore.stderrLog.filter { $0.localizedCaseInsensitiveContains(needle) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Diagnostics & Harness Stderr")
                        .font(.system(size: 17, weight: .bold, design: .rounded))
                        .foregroundStyle(theme.textPrimary)
                    Text("\(backendStore.stderrLog.count) buffered diagnostic lines")
                        .font(.caption)
                        .foregroundStyle(theme.textSecondary)
                }

                Spacer()

                TextField("Filter logs...", text: $filterText)
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 220)

                Button {
                    let all = filteredLines.joined(separator: "\n")
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(all, forType: .string)
                } label: {
                    Label("Copy All", systemImage: "doc.on.doc")
                }
                .disabled(filteredLines.isEmpty)

                Button("Clear") {
                    backendStore.clearStderrLog()
                }
                .disabled(backendStore.stderrLog.isEmpty)
            }

            if filteredLines.isEmpty {
                ContentUnavailableView(
                    "No Diagnostic Lines",
                    systemImage: "terminal",
                    description: Text("Stdio stderr, startup warnings, and non-JSON harness logs appear here.")
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 12))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 3) {
                        ForEach(Array(filteredLines.enumerated()), id: \.offset) { idx, line in
                            HStack(alignment: .top, spacing: 10) {
                                Text("\(idx + 1)")
                                    .font(.system(size: 11, design: .monospaced))
                                    .foregroundStyle(theme.textMuted)
                                    .frame(width: 34, alignment: .trailing)
                                Text(line)
                                    .font(.system(size: 12, design: .monospaced))
                                    .foregroundStyle(lineColor(line))
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }
                        }
                    }
                    .padding(14)
                }
                .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 12))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
            }
        }
        .padding(18)
        .background(theme.canvas)
    }

    private func lineColor(_ line: String) -> Color {
        let lower = line.lowercased()
        if lower.contains("error") || lower.contains("traceback") || lower.contains("exception") {
            return theme.danger
        }
        if lower.contains("warn") {
            return theme.warning
        }
        return theme.textPrimary
    }
}
