import SwiftUI
import ZeldaRemoteCore

/// Chat tabs above the timeline. Each tab is its own harness session.
struct SessionTabBar: View {
    @ObservedObject var sessions: StudioSessionStore

    @Environment(\.studioTheme) private var theme

    var body: some View {
        HStack(spacing: 4) {
            ForEach(sessions.tabs) { tab in
                SessionTabChip(
                    tab: tab,
                    backend: tab.backend,
                    isActive: tab.id == sessions.activeTabID,
                    onSelect: { sessions.activate(tab.id) },
                    onClose: { sessions.closeTab(tab.id) }
                )
            }

            Button {
                sessions.addTab()
            } label: {
                Image(systemName: "plus")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(theme.textSecondary)
                    .frame(width: 24, height: 24)
            }
            .buttonStyle(.plain)
            .help("New Tab (⌘T)")

            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background(theme.sidebar)
        .overlay(alignment: .bottom) {
            Rectangle().fill(theme.border).frame(height: 1)
        }
    }
}

private struct SessionTabChip: View {
    let tab: StudioSessionTab
    @ObservedObject var backend: BackendStore
    let isActive: Bool
    let onSelect: () -> Void
    let onClose: () -> Void

    @Environment(\.studioTheme) private var theme
    @State private var hovering = false

    private var needsAttention: Bool {
        backend.pendingPermission != nil || backend.pendingReview != nil
    }

    private var statusColor: Color? {
        if needsAttention { return theme.warning }
        if backend.isStreaming { return theme.primary }
        if backend.connectionState.isLive { return theme.success }
        return nil
    }

    var body: some View {
        HStack(spacing: 6) {
            if let statusColor {
                StatusDot(color: statusColor, pulsing: backend.isStreaming, size: 6)
            }
            Text(tab.title)
                .font(.system(size: 11.5, weight: isActive ? .semibold : .medium))
                .foregroundStyle(isActive ? theme.textPrimary : theme.textSecondary)
                .lineLimit(1)
            Button(action: onClose) {
                Image(systemName: "xmark")
                    .font(.system(size: 8.5, weight: .bold))
                    .foregroundStyle(theme.textMuted)
                    .opacity(isActive || hovering ? 1 : 0.35)
            }
            .buttonStyle(.plain)
            .help("Close Tab (⌥⌘W)")
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .frame(maxWidth: 220)
        .background(
            isActive ? theme.surfaceElevated : Color.clear,
            in: RoundedRectangle(cornerRadius: 7)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 7)
                .stroke(isActive ? theme.borderStrong : Color.clear, lineWidth: 1)
        )
        .contentShape(Rectangle())
        .onTapGesture(perform: onSelect)
        .onHover { hovering = $0 }
    }
}
