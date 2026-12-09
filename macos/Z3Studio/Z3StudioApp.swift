import AppKit
import SwiftUI
import ZeldaRemoteCore

@main
struct Z3StudioApp: App {
    @AppStorage("z3studio.theme") private var themeNameRaw: String = Z3ThemeName.hyrule.rawValue

    @StateObject private var profileStore = HarnessProfileStore()
    @StateObject private var sessions = StudioSessionStore()
    @StateObject private var evalStore = EvalRunnerStore()
    @StateObject private var taskLaneStore = ZRTaskLaneStore()
    @StateObject private var localServer = LocalQwenServerManager()

    @StateObject private var zoom = StudioZoomModel()

    @State private var selectedSection: WorkspaceSection = .chat
    @State private var showInspector = false
    @State private var showCommandPalette = false

    private var activeTheme: Z3ThemeName {
        Z3ThemeName(rawValue: themeNameRaw) ?? .hyrule
    }

    var body: some Scene {
        WindowGroup("Z3Studio") {
            StudioZoomedRoot(zoom: zoom.level) {
                MainWorkspaceView(
                    themeNameRaw: $themeNameRaw,
                    profileStore: profileStore,
                    sessions: sessions,
                    backendStore: sessions.activeBackend,
                    evalStore: evalStore,
                    taskLaneStore: taskLaneStore,
                    localServer: localServer,
                    selectedSection: $selectedSection,
                    showInspector: $showInspector,
                    showCommandPalette: $showCommandPalette
                )
                .environment(\.studioTheme, activeTheme.palette)
                .preferredColorScheme(.dark)
            }
            .frame(minWidth: 780, minHeight: 540)
            .onAppear { StudioZoomMonitor.shared.bind(zoom) }
            .task {
                await localServer.refreshStatus()
            }
            .onReceive(NotificationCenter.default.publisher(for: NSApplication.willTerminateNotification)) { _ in
                sessions.disconnectAll()
                evalStore.cancel()
                localServer.stopManagedServer()
            }
        }
        .windowStyle(.titleBar)
        .windowToolbarStyle(.unified(showsTitle: false))
        .defaultSize(width: 1380, height: 880)
        .commands {
            CommandMenu("Workspace") {
                Button("Chat & Subagents") { selectedSection = .chat }
                    .keyboardShortcut("1", modifiers: .command)
                Button("Task Lanes") { selectedSection = .tasks }
                    .keyboardShortcut("2", modifiers: .command)
                Button("Eval Lab") { selectedSection = .evals }
                    .keyboardShortcut("3", modifiers: .command)
                Button("Diagnostics & Stderr") { selectedSection = .logs }
                    .keyboardShortcut("4", modifiers: .command)
                Divider()
                Button("New Session") {
                    Task { try? await sessions.activeBackend.newSession() }
                }
                .keyboardShortcut("n", modifiers: .command)
                Button("New Tab") {
                    sessions.addTab()
                }
                .keyboardShortcut("t", modifiers: .command)
                Button("Close Tab") {
                    sessions.closeActiveTab()
                }
                .keyboardShortcut("w", modifiers: [.command, .option])
                Button("Next Tab") {
                    sessions.activateNext()
                }
                .keyboardShortcut("]", modifiers: [.command, .shift])
                Button("Command Palette…") {
                    showCommandPalette = true
                }
                .keyboardShortcut("k", modifiers: .command)
                Button("Stop Generation") {
                    Task { try? await sessions.activeBackend.cancelStream() }
                }
                .keyboardShortcut(".", modifiers: .command)
                Button("Restart Active Harness") {
                    Task { await sessions.activeBackend.restartActiveHarness() }
                }
                .keyboardShortcut("r", modifiers: .command)
                Button("Toggle Inspector") {
                    showInspector.toggle()
                }
                .keyboardShortcut("i", modifiers: [.command, .option])
                Divider()
                Button("Zoom In") { zoom.zoomIn() }
                    .keyboardShortcut("+", modifiers: .command)
                Button("Zoom Out") { zoom.zoomOut() }
                    .keyboardShortcut("-", modifiers: .command)
                Button("Actual Size") { zoom.reset() }
                    .keyboardShortcut("0", modifiers: .command)
                Divider()
                Menu("Palette") {
                    ForEach(Z3ThemeName.allCases) { themeCase in
                        Button {
                            themeNameRaw = themeCase.rawValue
                        } label: {
                            HStack {
                                Text(themeCase.displayName)
                                if activeTheme == themeCase {
                                    Image(systemName: "checkmark")
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

/// Workspace scale for Cmd++ / Cmd+- / Cmd+0. Persisted across launches.
final class StudioZoomModel: ObservableObject {
    static let storageKey = "z3studio.zoom"

    @Published private(set) var level: Double

    init() {
        let stored = UserDefaults.standard.object(forKey: Self.storageKey) as? Double
        level = StudioZoom.clamped(stored ?? 1)
    }

    func zoomIn() { set(StudioZoom.adjusted(level, by: StudioZoom.step)) }
    func zoomOut() { set(StudioZoom.adjusted(level, by: -StudioZoom.step)) }
    func reset() { set(1) }

    private func set(_ value: Double) {
        let next = StudioZoom.clamped(value)
        guard next != level else { return }
        level = next
        UserDefaults.standard.set(next, forKey: Self.storageKey)
    }
}

enum StudioZoom {
    static let minimum = 0.8
    static let maximum = 1.6
    static let step = 0.1

    enum Command {
        case zoomIn
        case zoomOut
        case actualSize
    }

    static func clamped(_ value: Double) -> Double {
        min(maximum, max(minimum, value))
    }

    static func adjusted(_ value: Double, by delta: Double) -> Double {
        let stepped = ((value + delta) / step).rounded() * step
        return clamped(stepped)
    }

    /// Keys the Workspace menu does not already bind.
    /// Cmd++ / Cmd+- / Cmd+0 are menu shortcuts. Cmd+= is the same physical
    /// key without Shift, and the keypad keys are separate.
    static func command(keyCode: UInt16, shift: Bool) -> Command? {
        switch keyCode {
        case 24 where !shift:
            return .zoomIn
        case 69:
            return .zoomIn
        case 78 where !shift:
            return .zoomOut
        case 82 where !shift:
            return .actualSize
        default:
            return nil
        }
    }
}

/// Lays the workspace out in the inverse of `zoom`, then scales it back to the
/// window so Cmd++ / Cmd+- resize the whole interface and the scroll views reflow.
private struct StudioZoomedRoot<Content: View>: View {
    var zoom: Double
    @ViewBuilder var content: () -> Content

    @ViewBuilder
    var body: some View {
        let scale = CGFloat(StudioZoom.clamped(zoom))
        if abs(scale - 1.0) < 0.001 {
            content()
        } else {
            GeometryReader { proxy in
                content()
                    .frame(width: proxy.size.width / scale, height: proxy.size.height / scale)
                    .scaleEffect(scale, anchor: .topLeading)
                    .frame(width: proxy.size.width, height: proxy.size.height, alignment: .topLeading)
            }
        }
    }
}

/// Catches Cmd+= and the keypad zoom keys. Cmd++ / Cmd+- / Cmd+0 come from the menu.
final class StudioZoomMonitor {
    static let shared = StudioZoomMonitor()

    private var monitor: Any?
    private weak var model: StudioZoomModel?

    func bind(_ model: StudioZoomModel) {
        self.model = model
        guard monitor == nil else { return }
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            self?.handle(event) ?? event
        }
    }

    private func handle(_ event: NSEvent) -> NSEvent? {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        guard flags.contains(.command),
              flags.isDisjoint(with: [.option, .control]),
              let model,
              let command = StudioZoom.command(keyCode: event.keyCode, shift: flags.contains(.shift))
        else {
            return event
        }
        switch command {
        case .zoomIn: model.zoomIn()
        case .zoomOut: model.zoomOut()
        case .actualSize: model.reset()
        }
        return nil
    }
}
