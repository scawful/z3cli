import SwiftUI
import ZeldaRemoteCore

struct PermissionApprovalSheet: View {
    let permission: ZRPendingPermission
    @ObservedObject var store: BackendStore
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Image(systemName: "hand.raised.fill")
                    .foregroundStyle(.orange)
                Text("Tool Permission Request")
                    .font(.headline)
                Spacer()
            }

            LabeledContent("Tool", value: permission.server.isEmpty ? permission.name : "\(permission.server) · \(permission.name)")

            ScrollView {
                Text(permission.arguments)
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(8)
            }
            .frame(height: 180)
            .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 8))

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
            }
        }
        .padding(18)
        .frame(width: 540)
    }
}

struct WriteReviewSheet: View {
    let review: ZRPendingReview
    @ObservedObject var store: BackendStore
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Image(systemName: "doc.badge.gearshape")
                    .foregroundStyle(.blue)
                Text("Write Review · \(review.name)")
                    .font(.headline)
                Spacer()
                Text(review.reviewId)
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
            }

            if !review.summary.isEmpty {
                Text(review.summary)
                    .font(.callout)
            }

            if !review.paths.isEmpty {
                Text("Files: \(review.paths.joined(separator: ", "))")
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
            }

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(review.diffLines.enumerated()), id: \.offset) { _, line in
                        Text(line)
                            .font(.system(.caption, design: .monospaced))
                            .foregroundStyle(diffColor(for: line))
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    if review.omitted > 0 {
                        Text("... (\(review.omitted) diff lines omitted)")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .padding(.top, 4)
                    }
                }
                .padding(8)
            }
            .frame(height: 240)
            .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 8))

            if !review.verificationCommands.isEmpty {
                Text("Verify: \(review.verificationCommands.joined(separator: " && "))")
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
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
            }
        }
        .padding(18)
        .frame(width: 640)
    }

    private func diffColor(for line: String) -> Color {
        if line.hasPrefix("+") && !line.hasPrefix("+++") {
            return .green
        }
        if line.hasPrefix("-") && !line.hasPrefix("---") {
            return .red
        }
        if line.hasPrefix("@@") {
            return .cyan
        }
        return .primary
    }
}
