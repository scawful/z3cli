import Foundation

/// One chat tab. Each tab owns its own `BackendStore`, and therefore its own
/// `z3cli --serve` process, so tabs never share permissions, checkpoints, or history.
@MainActor
public struct StudioSessionTab: Identifiable {
    public let id: UUID
    public let backend: BackendStore

    public init(id: UUID = UUID(), backend: BackendStore) {
        self.id = id
        self.backend = backend
    }

    /// Short label derived from the first user message, or "New chat" when empty.
    public var title: String {
        Self.title(forFirstUserMessage: backend.messages.first(where: { $0.role == "user" })?.content)
    }

    public static func title(forFirstUserMessage text: String?) -> String {
        guard let text else { return "New chat" }
        let collapsed = text
            .split(whereSeparator: { $0.isWhitespace })
            .joined(separator: " ")
        guard !collapsed.isEmpty else { return "New chat" }
        if collapsed.count <= 32 { return collapsed }
        return String(collapsed.prefix(31)) + "…"
    }
}

/// Owns the chat tabs for the app window. Always holds at least one tab.
@MainActor
public final class StudioSessionStore: ObservableObject {
    @Published public private(set) var tabs: [StudioSessionTab] = []
    @Published public private(set) var activeTabID: UUID
    /// Text queued for the active composer (for example a path from the workspace browser).
    /// The chat view consumes it and clears it.
    @Published public var pendingComposerText: String?

    private let makeBackend: @MainActor () -> BackendStore

    public init(makeBackend: @escaping @MainActor () -> BackendStore = { BackendStore() }) {
        self.makeBackend = makeBackend
        let first = StudioSessionTab(backend: makeBackend())
        tabs = [first]
        activeTabID = first.id
    }

    public var activeTab: StudioSessionTab {
        // `tabs` is never empty, and `activeTabID` always names one of them.
        tabs.first(where: { $0.id == activeTabID }) ?? tabs[0]
    }

    public var activeBackend: BackendStore { activeTab.backend }

    @discardableResult
    public func addTab(activate: Bool = true) -> StudioSessionTab {
        let tab = StudioSessionTab(backend: makeBackend())
        tabs.append(tab)
        if activate { activeTabID = tab.id }
        return tab
    }

    public func activate(_ id: UUID) {
        guard tabs.contains(where: { $0.id == id }) else { return }
        activeTabID = id
    }

    /// Activates the next tab, wrapping around.
    public func activateNext() {
        guard tabs.count > 1, let index = tabs.firstIndex(where: { $0.id == activeTabID }) else { return }
        activeTabID = tabs[(index + 1) % tabs.count].id
    }

    /// Closes a tab and disconnects its harness. Closing the last tab replaces it with a fresh one.
    public func closeTab(_ id: UUID) {
        guard let index = tabs.firstIndex(where: { $0.id == id }) else { return }
        let closing = tabs.remove(at: index)
        closing.backend.disconnect()
        if tabs.isEmpty {
            let replacement = StudioSessionTab(backend: makeBackend())
            tabs = [replacement]
            activeTabID = replacement.id
            return
        }
        if activeTabID == id {
            activeTabID = tabs[min(index, tabs.count - 1)].id
        }
    }

    public func closeActiveTab() {
        closeTab(activeTabID)
    }

    public func disconnectAll() {
        for tab in tabs {
            tab.backend.disconnect()
        }
    }

    /// Queues text for the active composer.
    public func insertIntoComposer(_ text: String) {
        pendingComposerText = text
    }
}
