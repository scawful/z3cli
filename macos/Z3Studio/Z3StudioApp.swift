import AppKit
import SwiftUI
import ZeldaRemoteCore

@main
struct Z3StudioApp: App {
    @AppStorage("z3studio.theme") private var themeNameRaw: String = Z3ThemeName.hyrule.rawValue

    @StateObject private var profileStore = HarnessProfileStore()
    @StateObject private var backendStore = BackendStore()
    @StateObject private var evalStore = EvalRunnerStore()
    @StateObject private var localServer = LocalQwenServerManager()

    @State private var selectedSection: WorkspaceSection = .chat
    @State private var showInspector = false

    private var activeTheme: Z3ThemeName {
        Z3ThemeName(rawValue: themeNameRaw) ?? .hyrule
    }

    var body: some Scene {
        WindowGroup("Z3Studio") {
            MainWorkspaceView(
                themeNameRaw: $themeNameRaw,
                profileStore: profileStore,
                backendStore: backendStore,
                evalStore: evalStore,
                localServer: localServer,
                selectedSection: $selectedSection,
                showInspector: $showInspector
            )
            .environment(\.studioTheme, activeTheme.palette)
            .preferredColorScheme(.dark)
            .frame(minWidth: 1080, minHeight: 700)
            .task {
                await localServer.refreshStatus()
            }
            .onReceive(NotificationCenter.default.publisher(for: NSApplication.willTerminateNotification)) { _ in
                backendStore.disconnect()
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
                Button("Eval Lab") { selectedSection = .evals }
                    .keyboardShortcut("2", modifiers: .command)
                Button("Diagnostics & Stderr") { selectedSection = .logs }
                    .keyboardShortcut("3", modifiers: .command)
                Divider()
                Button("New Session") {
                    Task { try? await backendStore.newSession() }
                }
                .keyboardShortcut("n", modifiers: .command)
                Button("Restart Active Harness") {
                    Task { await backendStore.restartActiveHarness() }
                }
                .keyboardShortcut("r", modifiers: .command)
                Button("Toggle Inspector") {
                    showInspector.toggle()
                }
                .keyboardShortcut("i", modifiers: [.command, .option])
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
