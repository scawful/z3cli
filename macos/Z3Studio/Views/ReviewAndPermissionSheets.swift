import SwiftUI
import ZeldaRemoteCore

struct PermissionApprovalSheet: View {
    let permission: ZRPendingPermission
    @ObservedObject var store: BackendStore

    @Environment(\.studioTheme) private var theme
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Image(systemName: "hand.raised.fill")
                    .font(.system(size: 16))
                    .foregroundStyle(theme.warning)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Tool Permission Request")
                        .font(.system(size: 15, weight: .bold, design: .rounded))
                        .foregroundStyle(theme.textPrimary)
                    Text(permission.server.isEmpty ? permission.name : "\(permission.server) · \(permission.name)")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(theme.navi)
                }
                Spacer()
            }

            ScrollView {
                Text(permission.arguments)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(theme.textPrimary)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
            }
            .frame(height: 190)
            .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 10))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))

            HStack {
                Button("Deny Once", role: .destructive) {
                    Task { try? await store.denyTool() }
                    dismiss()
                }
                Button("Deny Session", role: .destructive) {
                    Task { try? await store.denyToolForSession() }
                    dismiss()
                }
                Spacer()
                Button("Allow Session") {
                    Task { try? await store.approveToolForSession() }
                    dismiss()
                }
                Button("Allow Once") {
                    Task { try? await store.approveTool() }
                    dismiss()
                }
                .buttonStyle(.borderedProminent)
                .tint(theme.primary)
                .foregroundStyle(Color.black)
            }
        }
        .padding(18)
        .frame(width: 560)
        .background(theme.canvas)
    }
}

struct WriteReviewSheet: View {
    let review: ZRPendingReview
    @ObservedObject var store: BackendStore

    @Environment(\.studioTheme) private var theme
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 10) {
                Image(systemName: "doc.badge.gearshape.fill")
                    .font(.system(size: 16))
                    .foregroundStyle(theme.navi)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Write Diff Review · \(review.name)")
                        .font(.system(size: 15, weight: .bold, design: .rounded))
                        .foregroundStyle(theme.textPrimary)
                    if !review.paths.isEmpty {
                        Text(review.paths.joined(separator: ", "))
                            .font(.system(size: 11.5, design: .monospaced))
                            .foregroundStyle(theme.textSecondary)
                    }
                }
                Spacer()
                StudioBadge(text: review.reviewId, color: theme.textSecondary)
            }

            if !review.summary.isEmpty {
                Text(review.summary)
                    .font(.callout)
                    .foregroundStyle(theme.textSecondary)
            }

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(review.diffLines.enumerated()), id: \.offset) { idx, line in
                        HStack(spacing: 8) {
                            Text("\(idx + 1)")
                                .font(.system(size: 10.5, design: .monospaced))
                                .foregroundStyle(theme.textMuted)
                                .frame(width: 30, alignment: .trailing)
                            Text(line)
                                .font(.system(size: 12, design: .monospaced))
                                .foregroundStyle(diffColor(for: line))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2)
                        .background(diffBackground(for: line))
                    }
                    if review.omitted > 0 {
                        Text("... (\(review.omitted) diff lines omitted)")
                            .font(.caption)
                            .foregroundStyle(theme.textMuted)
                            .padding(8)
                    }
                }
            }
            .frame(height: 260)
            .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 10))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))

            if !review.verificationCommands.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: "checkmark.shield")
                        .foregroundStyle(theme.farore)
                    Text(review.verificationCommands.joined(separator: " && "))
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(theme.textSecondary)
                        .textSelection(.enabled)
                }
            }

            HStack {
                Button("Reject & Rollback", role: .destructive) {
                    Task { try? await store.rejectReview() }
                    dismiss()
                }
                Spacer()
                Button("Accept Changes") {
                    Task { try? await store.acceptReview() }
                    dismiss()
                }
                .buttonStyle(.borderedProminent)
                .tint(theme.primary)
                .foregroundStyle(Color.black)
            }
        }
        .padding(18)
        .frame(width: 680)
        .background(theme.canvas)
    }

    private func diffColor(for line: String) -> Color {
        if line.hasPrefix("+") && !line.hasPrefix("+++") {
            return theme.farore
        }
        if line.hasPrefix("-") && !line.hasPrefix("---") {
            return theme.din
        }
        if line.hasPrefix("@@") {
            return theme.navi
        }
        return theme.textPrimary
    }

    private func diffBackground(for line: String) -> Color {
        if line.hasPrefix("+") && !line.hasPrefix("+++") {
            return theme.farore.opacity(0.08)
        }
        if line.hasPrefix("-") && !line.hasPrefix("---") {
            return theme.din.opacity(0.08)
        }
        if line.hasPrefix("@@") {
            return theme.navi.opacity(0.08)
        }
        return Color.clear
    }
}
