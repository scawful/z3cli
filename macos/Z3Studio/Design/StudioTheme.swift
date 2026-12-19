import SwiftUI

enum Z3ThemeName: String, CaseIterable, Identifiable, Sendable {
    case hyrule
    case labrynna
    case twilight
    case subrosia
    case highContrast

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .hyrule: return "Hyrule"
        case .labrynna: return "Labrynna"
        case .twilight: return "Twilight"
        case .subrosia: return "Subrosia"
        case .highContrast: return "High Contrast"
        }
    }

    var palette: StudioPalette {
        switch self {
        case .hyrule:
            return StudioPalette(
                name: self,
                primary: Color(hex: 0xF5C542),
                accent: Color(hex: 0xF59E0B),
                canvas: Color(hex: 0x101116),
                sidebar: Color(hex: 0x14161D),
                surface: Color(hex: 0x191C25),
                surfaceElevated: Color(hex: 0x202430),
                codeBackground: Color(hex: 0x0C0E13),
                composerBackground: Color(hex: 0x171A23),
                userBubble: Color(hex: 0x252218),
                border: Color.white.opacity(0.08),
                borderStrong: Color(hex: 0xF5C542).opacity(0.35),
                textPrimary: Color(hex: 0xF3F4F6),
                textSecondary: Color(hex: 0xA1A8B8),
                textMuted: Color(hex: 0x6B7285)
            )
        case .labrynna:
            return StudioPalette(
                name: self,
                primary: Color(hex: 0x38BDF8),
                accent: Color(hex: 0x2DD4BF),
                canvas: Color(hex: 0x0D131A),
                sidebar: Color(hex: 0x111923),
                surface: Color(hex: 0x151F2C),
                surfaceElevated: Color(hex: 0x1B2738),
                codeBackground: Color(hex: 0x090E14),
                composerBackground: Color(hex: 0x131D29),
                userBubble: Color(hex: 0x13283A),
                border: Color.white.opacity(0.08),
                borderStrong: Color(hex: 0x38BDF8).opacity(0.38),
                textPrimary: Color(hex: 0xECF4FF),
                textSecondary: Color(hex: 0x9BB0C9),
                textMuted: Color(hex: 0x607792)
            )
        case .twilight:
            return StudioPalette(
                name: self,
                primary: Color(hex: 0xA78BFA),
                accent: Color(hex: 0xFB923C),
                canvas: Color(hex: 0x100E18),
                sidebar: Color(hex: 0x151220),
                surface: Color(hex: 0x1A1728),
                surfaceElevated: Color(hex: 0x221E33),
                codeBackground: Color(hex: 0x0B0912),
                composerBackground: Color(hex: 0x181525),
                userBubble: Color(hex: 0x251E3B),
                border: Color.white.opacity(0.08),
                borderStrong: Color(hex: 0xA78BFA).opacity(0.40),
                textPrimary: Color(hex: 0xF2EEFF),
                textSecondary: Color(hex: 0xABA2C4),
                textMuted: Color(hex: 0x71688A)
            )
        case .subrosia:
            return StudioPalette(
                name: self,
                primary: Color(hex: 0xF87171),
                accent: Color(hex: 0xFBBF24),
                canvas: Color(hex: 0x150F10),
                sidebar: Color(hex: 0x1B1315),
                surface: Color(hex: 0x22171A),
                surfaceElevated: Color(hex: 0x2B1E22),
                codeBackground: Color(hex: 0x0F0A0B),
                composerBackground: Color(hex: 0x201619),
                userBubble: Color(hex: 0x311B1D),
                border: Color.white.opacity(0.08),
                borderStrong: Color(hex: 0xF87171).opacity(0.38),
                textPrimary: Color(hex: 0xFDF2EE),
                textSecondary: Color(hex: 0xCEB4B0),
                textMuted: Color(hex: 0x9B807E)
            )
        case .highContrast:
            return StudioPalette(
                name: self,
                primary: Color(hex: 0xFFE066),
                accent: Color(hex: 0x5CE1E6),
                canvas: Color(hex: 0x050608),
                sidebar: Color(hex: 0x0A0C10),
                surface: Color(hex: 0x11151C),
                surfaceElevated: Color(hex: 0x191F29),
                codeBackground: Color(hex: 0x030406),
                composerBackground: Color(hex: 0x0E1218),
                userBubble: Color(hex: 0x1A2230),
                border: Color.white.opacity(0.24),
                borderStrong: Color(hex: 0xFFE066).opacity(0.75),
                textPrimary: Color(hex: 0xFFFFFF),
                textSecondary: Color(hex: 0xD6DEEB),
                textMuted: Color(hex: 0xA8B5C9)
            )
        }
    }
}

struct StudioPalette: Sendable {
    let name: Z3ThemeName
    let primary: Color
    let accent: Color
    let canvas: Color
    let sidebar: Color
    let surface: Color
    let surfaceElevated: Color
    let codeBackground: Color
    let composerBackground: Color
    let userBubble: Color
    let border: Color
    let borderStrong: Color
    let textPrimary: Color
    let textSecondary: Color
    let textMuted: Color

    // Semantic Oracle pantheon colors (constant across palettes).
    let din = Color(hex: 0xF87171)
    let nayru = Color(hex: 0x60A5FA)
    let farore = Color(hex: 0x34D399)
    let navi = Color(hex: 0x38BDF8)
    let veran = Color(hex: 0xA78BFA)
    let majora = Color(hex: 0xFB923C)
    let success = Color(hex: 0x34D399)
    let warning = Color(hex: 0xFBBF24)
    let danger = Color(hex: 0xF87171)

    func tint(forModel name: String) -> Color {
        let lower = name.lowercased()
        if lower.contains("orchestrator") || lower.contains("qwen4") {
            return primary
        }
        if lower.contains("hylia") || lower.contains("mythic") || lower.contains("somaria") {
            return Color(hex: 0xEC4899) // hylia pink
        }
        if lower.contains("zelda") || lower.contains("oracle-pro") {
            return primary
        }
        if lower.contains("vision") || lower.contains("gemma") {
            return majora
        }
        if lower.contains("din") { return din }
        if lower.contains("nayru") { return nayru }
        if lower.contains("farore") || lower.contains("maple") { return farore }
        if lower.contains("navi") { return navi }
        if lower.contains("research") { return farore }
        return accent
    }
}

private struct StudioThemeKey: EnvironmentKey {
    static let defaultValue: StudioPalette = Z3ThemeName.hyrule.palette
}

extension EnvironmentValues {
    var studioTheme: StudioPalette {
        get { self[StudioThemeKey.self] }
        set { self[StudioThemeKey.self] = newValue }
    }
}

extension Color {
    init(hex: UInt32, opacity: Double = 1.0) {
        let r = Double((hex >> 16) & 0xFF) / 255.0
        let g = Double((hex >> 8) & 0xFF) / 255.0
        let b = Double(hex & 0xFF) / 255.0
        self.init(.sRGB, red: r, green: g, blue: b, opacity: opacity)
    }
}

struct TriforceEmblem: View {
    var size: CGFloat = 18
    var color: Color

    var body: some View {
        Canvas { context, canvasSize in
            let w = canvasSize.width
            let h = canvasSize.height
            let gap = w * 0.045

            func drawTriangle(top: CGPoint, left: CGPoint, right: CGPoint) {
                var p = Path()
                p.move(to: top)
                p.addLine(to: right)
                p.addLine(to: left)
                p.closeSubpath()
                context.fill(p, with: .color(color))
            }

            let midX = w * 0.5
            let midY = h * 0.5
            drawTriangle(
                top: CGPoint(x: midX, y: h * 0.04),
                left: CGPoint(x: w * 0.27 + gap * 0.3, y: midY - gap * 0.4),
                right: CGPoint(x: w * 0.73 - gap * 0.3, y: midY - gap * 0.4)
            )
            drawTriangle(
                top: CGPoint(x: w * 0.27 - gap * 0.2, y: midY + gap * 0.4),
                left: CGPoint(x: w * 0.04, y: h * 0.96),
                right: CGPoint(x: midX - gap * 0.5, y: h * 0.96)
            )
            drawTriangle(
                top: CGPoint(x: w * 0.73 + gap * 0.2, y: midY + gap * 0.4),
                left: CGPoint(x: midX + gap * 0.5, y: h * 0.96),
                right: CGPoint(x: w * 0.96, y: h * 0.96)
            )
        }
        .frame(width: size, height: size)
    }
}

struct StudioBadge: View {
    let text: String
    var color: Color
    var filled: Bool = false

    var body: some View {
        Text(text)
            .font(.system(size: 11, weight: .medium, design: .rounded))
            .padding(.horizontal, 7)
            .padding(.vertical, 2.5)
            .foregroundStyle(filled ? Color.black.opacity(0.88) : color)
            .background(
                filled ? color : color.opacity(0.14),
                in: Capsule()
            )
            .overlay(
                Capsule().stroke(color.opacity(filled ? 0 : 0.28), lineWidth: 0.75)
            )
    }
}

struct StatusDot: View {
    let color: Color
    var pulsing: Bool = false
    var size: CGFloat = 8

    @State private var pulse = false

    var body: some View {
        ZStack {
            if pulsing {
                Circle()
                    .fill(color.opacity(0.4))
                    .frame(width: size * 2.1, height: size * 2.1)
                    .scaleEffect(pulse ? 1.15 : 0.7)
                    .opacity(pulse ? 0.15 : 0.65)
            }
            Circle()
                .fill(color)
                .frame(width: size, height: size)
                .shadow(color: color.opacity(0.6), radius: pulsing ? 4 : 2)
        }
        .onAppear {
            guard pulsing else { return }
            withAnimation(.easeInOut(duration: 0.9).repeatForever(autoreverses: true)) {
                pulse = true
            }
        }
    }
}
