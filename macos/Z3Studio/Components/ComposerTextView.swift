import AppKit
import SwiftUI

struct ComposerTextView: View {
    @Binding var text: String
    let placeholder: String
    var isEnabled: Bool = true
    var onSubmit: () -> Void

    @Environment(\.studioTheme) private var theme
    @State private var measuredHeight: CGFloat = 38

    var body: some View {
        ZStack(alignment: .topLeading) {
            if text.isEmpty {
                Text(placeholder)
                    .font(.system(size: 13.5))
                    .foregroundStyle(theme.textMuted)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 9)
                    .allowsHitTesting(false)
            }

            ComposerNSTextViewWrapper(
                text: $text,
                measuredHeight: $measuredHeight,
                isEnabled: isEnabled,
                textColor: NSColor(theme.textPrimary),
                tintColor: NSColor(theme.primary),
                onSubmit: onSubmit
            )
            .frame(height: min(max(measuredHeight, 38), 160))
        }
    }
}

private struct ComposerNSTextViewWrapper: NSViewRepresentable {
    @Binding var text: String
    @Binding var measuredHeight: CGFloat
    var isEnabled: Bool
    var textColor: NSColor
    var tintColor: NSColor
    var onSubmit: () -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(self)
    }

    func makeNSView(context: Context) -> NSScrollView {
        let scrollView = NSScrollView()
        scrollView.hasVerticalScroller = true
        scrollView.hasHorizontalScroller = false
        scrollView.autohidesScrollers = true
        scrollView.borderType = .noBorder
        scrollView.drawsBackground = false

        let textView = SubmitAwareTextView()
        textView.delegate = context.coordinator
        textView.onSubmit = context.coordinator.submitAction
        textView.font = NSFont.systemFont(ofSize: 13.5)
        textView.textColor = textColor
        textView.insertionPointColor = tintColor
        textView.drawsBackground = false
        textView.isRichText = false
        textView.isAutomaticQuoteSubstitutionEnabled = false
        textView.isAutomaticDashSubstitutionEnabled = false
        textView.isAutomaticTextReplacementEnabled = false
        textView.isVerticallyResizable = true
        textView.isHorizontallyResizable = false
        textView.autoresizingMask = [.width]
        textView.textContainerInset = NSSize(width: 2, height: 8)
        textView.textContainer?.widthTracksTextView = true

        scrollView.documentView = textView
        context.coordinator.textView = textView
        return scrollView
    }

    func updateNSView(_ scrollView: NSScrollView, context: Context) {
        context.coordinator.parent = self
        guard let textView = scrollView.documentView as? SubmitAwareTextView else { return }
        textView.onSubmit = context.coordinator.submitAction
        textView.isEditable = isEnabled
        textView.textColor = textColor
        textView.insertionPointColor = tintColor
        if textView.string != text {
            textView.string = text
            context.coordinator.recalculateHeight(textView)
        }
    }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: ComposerNSTextViewWrapper
        weak var textView: SubmitAwareTextView?

        init(_ parent: ComposerNSTextViewWrapper) {
            self.parent = parent
        }

        var submitAction: () -> Void {
            { [weak self] in
                self?.parent.onSubmit()
            }
        }

        func textDidChange(_ notification: Notification) {
            guard let tv = notification.object as? SubmitAwareTextView else { return }
            parent.text = tv.string
            recalculateHeight(tv)
        }

        func recalculateHeight(_ textView: NSTextView) {
            guard let lm = textView.layoutManager, let tc = textView.textContainer else { return }
            lm.ensureLayout(for: tc)
            let usedRect = lm.usedRect(for: tc)
            let nextHeight = max(38, usedRect.height + textView.textContainerInset.height * 2)
            if abs(nextHeight - parent.measuredHeight) > 1 {
                DispatchQueue.main.async {
                    self.parent.measuredHeight = nextHeight
                }
            }
        }
    }
}

final class SubmitAwareTextView: NSTextView {
    var onSubmit: (() -> Void)?

    override func keyDown(with event: NSEvent) {
        let isReturn = event.keyCode == 36 || event.keyCode == 76
        if isReturn && !hasMarkedText() {
            let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            let wantsNewline = flags.contains(.shift) || flags.contains(.option) || flags.contains(.control)
            if !wantsNewline {
                onSubmit?()
                return
            }
        }
        super.keyDown(with: event)
    }
}
