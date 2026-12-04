import AppKit
import SwiftUI

struct MarkdownMessageView: View {
    let markdown: String
    @Environment(\.studioTheme) private var theme

    var body: some View {
        let blocks = MarkdownBlockParser.parse(markdown)
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                renderBlock(block)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder
    private func renderBlock(_ block: MarkdownBlock) -> some View {
        switch block {
        case let .heading(level, text):
            inlineText(text)
                .font(headingFont(level))
                .foregroundStyle(theme.textPrimary)
                .padding(.top, level == 1 ? 6 : 3)
                .textSelection(.enabled)

        case let .codeBlock(language, code):
            StudioCodeBlockView(language: language, code: code)

        case let .blockquote(text):
            HStack(alignment: .top, spacing: 10) {
                RoundedRectangle(cornerRadius: 1.5)
                    .fill(theme.primary.opacity(0.65))
                    .frame(width: 3)
                inlineText(text)
                    .font(.system(size: 13.5))
                    .foregroundStyle(theme.textSecondary)
                    .textSelection(.enabled)
            }
            .padding(.vertical, 2)

        case let .bulletList(items):
            VStack(alignment: .leading, spacing: 5) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    HStack(alignment: .top, spacing: 8) {
                        Text("•")
                            .font(.system(size: 13.5, weight: .bold))
                            .foregroundStyle(theme.primary)
                            .frame(width: 12, alignment: .center)
                        inlineText(item)
                            .font(.system(size: 13.5))
                            .lineSpacing(3.5)
                            .foregroundStyle(theme.textPrimary)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }

        case let .orderedList(items):
            VStack(alignment: .leading, spacing: 5) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    HStack(alignment: .top, spacing: 8) {
                        Text("\(item.index).")
                            .font(.system(size: 13, weight: .semibold, design: .monospaced))
                            .foregroundStyle(theme.primary)
                            .frame(minWidth: 20, alignment: .trailing)
                        inlineText(item.text)
                            .font(.system(size: 13.5))
                            .lineSpacing(3.5)
                            .foregroundStyle(theme.textPrimary)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }

        case .divider:
            Rectangle()
                .fill(theme.border)
                .frame(height: 1)
                .padding(.vertical, 4)

        case let .paragraph(text):
            inlineText(text)
                .font(.system(size: 13.5))
                .lineSpacing(4)
                .foregroundStyle(theme.textPrimary)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func headingFont(_ level: Int) -> Font {
        switch level {
        case 1: return .system(size: 18, weight: .bold, design: .rounded)
        case 2: return .system(size: 15.5, weight: .semibold, design: .rounded)
        default: return .system(size: 14, weight: .semibold, design: .rounded)
        }
    }

    private func inlineText(_ raw: String) -> Text {
        let options = AttributedString.MarkdownParsingOptions(
            interpretedSyntax: .inlineOnlyPreservingWhitespace
        )
        if let attr = try? AttributedString(markdown: raw, options: options) {
            return Text(attr)
        }
        return Text(raw)
    }
}

private struct StudioCodeBlockView: View {
    let language: String
    let code: String

    @Environment(\.studioTheme) private var theme
    @State private var copied = false

    private var normalizedLanguageLabel: String {
        let lower = language.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        switch lower {
        case "asm", "65816", "snes", "asar": return "65816 ASM"
        case "json", "jsonl": return "JSON"
        case "py", "python": return "PYTHON"
        case "sh", "bash", "zsh", "shell": return "SHELL"
        case "swift": return "SWIFT"
        case "toml": return "TOML"
        case "": return "CODE"
        default: return lower.uppercased()
        }
    }

    private var lineCount: Int {
        max(1, code.split(separator: "\n", omittingEmptySubsequences: false).count)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Text(normalizedLanguageLabel)
                    .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                    .foregroundStyle(theme.primary)
                Text("· \(lineCount) lines")
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(theme.textMuted)
                Spacer()
                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(code, forType: .string)
                    copied = true
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                        copied = false
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: copied ? "checkmark" : "doc.on.doc")
                        Text(copied ? "Copied" : "Copy")
                    }
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(copied ? theme.success : theme.textSecondary)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 5))
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(Color.white.opacity(0.035))

            Rectangle()
                .fill(theme.border)
                .frame(height: 1)

            ScrollView(.horizontal, showsIndicators: true) {
                Text(CodeSyntaxHighlighter.highlight(code: code, language: language, theme: theme))
                    .font(.system(size: 12.5, weight: .regular, design: .monospaced))
                    .lineSpacing(3.2)
                    .textSelection(.enabled)
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 10))
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .stroke(theme.border, lineWidth: 1)
        )
    }
}

private enum MarkdownBlock {
    case heading(Int, String)
    case codeBlock(String, String)
    case blockquote(String)
    case bulletList([String])
    case orderedList([(index: Int, text: String)])
    case divider
    case paragraph(String)
}

private enum MarkdownBlockParser {
    static func parse(_ source: String) -> [MarkdownBlock] {
        let lines = source.replacingOccurrences(of: "\r\n", with: "\n")
            .split(separator: "\n", omittingEmptySubsequences: false)
            .map(String.init)

        var blocks: [MarkdownBlock] = []
        var idx = 0
        var paragraphBuffer: [String] = []

        func flushParagraph() {
            guard !paragraphBuffer.isEmpty else { return }
            let joined = paragraphBuffer.joined(separator: "\n")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            paragraphBuffer.removeAll()
            if !joined.isEmpty {
                blocks.append(.paragraph(joined))
            }
        }

        while idx < lines.count {
            let line = lines[idx]
            let trimmed = line.trimmingCharacters(in: .whitespaces)

            if trimmed.hasPrefix("```") {
                flushParagraph()
                let lang = String(trimmed.dropFirst(3)).trimmingCharacters(in: .whitespaces)
                idx += 1
                var codeLines: [String] = []
                while idx < lines.count {
                    if lines[idx].trimmingCharacters(in: .whitespaces).hasPrefix("```") {
                        idx += 1
                        break
                    }
                    codeLines.append(lines[idx])
                    idx += 1
                }
                blocks.append(.codeBlock(lang, codeLines.joined(separator: "\n")))
                continue
            }

            if trimmed.isEmpty {
                flushParagraph()
                idx += 1
                continue
            }

            if trimmed == "---" || trimmed == "***" {
                flushParagraph()
                blocks.append(.divider)
                idx += 1
                continue
            }

            if trimmed.hasPrefix("### ") {
                flushParagraph()
                blocks.append(.heading(3, String(trimmed.dropFirst(4))))
                idx += 1
                continue
            }
            if trimmed.hasPrefix("## ") {
                flushParagraph()
                blocks.append(.heading(2, String(trimmed.dropFirst(3))))
                idx += 1
                continue
            }
            if trimmed.hasPrefix("# ") {
                flushParagraph()
                blocks.append(.heading(1, String(trimmed.dropFirst(2))))
                idx += 1
                continue
            }

            if trimmed.hasPrefix(">") {
                flushParagraph()
                var quoteLines: [String] = []
                while idx < lines.count {
                    let qt = lines[idx].trimmingCharacters(in: .whitespaces)
                    guard qt.hasPrefix(">") else { break }
                    let body = qt.dropFirst().trimmingCharacters(in: .whitespaces)
                    quoteLines.append(body)
                    idx += 1
                }
                blocks.append(.blockquote(quoteLines.joined(separator: "\n")))
                continue
            }

            if trimmed.hasPrefix("- ") || trimmed.hasPrefix("* ") {
                flushParagraph()
                var items: [String] = []
                while idx < lines.count {
                    let lt = lines[idx].trimmingCharacters(in: .whitespaces)
                    if lt.hasPrefix("- ") || lt.hasPrefix("* ") {
                        items.append(String(lt.dropFirst(2)))
                        idx += 1
                    } else {
                        break
                    }
                }
                blocks.append(.bulletList(items))
                continue
            }

            if let firstMatch = parseOrderedItem(trimmed) {
                flushParagraph()
                var items: [(index: Int, text: String)] = [firstMatch]
                idx += 1
                while idx < lines.count {
                    let lt = lines[idx].trimmingCharacters(in: .whitespaces)
                    if let next = parseOrderedItem(lt) {
                        items.append(next)
                        idx += 1
                    } else {
                        break
                    }
                }
                blocks.append(.orderedList(items))
                continue
            }

            paragraphBuffer.append(line)
            idx += 1
        }

        flushParagraph()
        return blocks
    }

    private static func parseOrderedItem(_ line: String) -> (index: Int, text: String)? {
        guard let dotIdx = line.firstIndex(of: ".") else { return nil }
        let numPart = line[..<dotIdx]
        guard !numPart.isEmpty, let num = Int(numPart) else { return nil }
        let afterDot = line.index(after: dotIdx)
        guard afterDot < line.endIndex, line[afterDot] == " " else { return nil }
        let text = String(line[line.index(after: afterDot)...])
        return (num, text)
    }
}

private enum CodeSyntaxHighlighter {
    private static let asmKeywords: Set<String> = [
        "LDA", "LDX", "LDY", "STA", "STX", "STY", "STZ",
        "ADC", "SBC", "CMP", "CPX", "CPY", "INC", "DEC", "INX", "DEX", "INY", "DEY",
        "AND", "ORA", "EOR", "BIT", "ASL", "LSR", "ROL", "ROR",
        "BRA", "BRL", "BCC", "BCS", "BEQ", "BNE", "BMI", "BPL", "BVC", "BVS",
        "JMP", "JSR", "JSL", "JML", "RTS", "RTL", "RTI",
        "PHP", "PLP", "PHA", "PLA", "PHX", "PLX", "PHY", "PLY", "PHB", "PLB", "PHD", "PLD",
        "REP", "SEP", "CLC", "SEC", "CLI", "SEI", "CLV", "CLD", "SED",
        "TAX", "TXA", "TAY", "TYA", "TSX", "TXS", "TXY", "TYX", "TCD", "TDC", "TCS", "TSC",
        "XBA", "XCE", "MVN", "MVP", "PEA", "PEI", "PER", "NOP", "WAI", "STP",
        "LOROM", "HIROM", "ORG", "NAMESPACE", "INCBIN", "INCSRC", "MACRO", "ENDMACRO",
    ]

    static func highlight(code: String, language: String, theme: StudioPalette) -> AttributedString {
        var result = AttributedString(code)
        result.foregroundColor = theme.textPrimary

        let lower = language.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let isAsm = lower.isEmpty || lower == "asm" || lower == "65816" || lower == "snes" || lower == "asar"
        let nsText = code as NSString
        let fullRange = NSRange(location: 0, length: nsText.length)

        func applyColor(_ regex: NSRegularExpression?, color: Color) {
            guard let regex else { return }
            for match in regex.matches(in: code, range: fullRange) {
                if let swiftRange = Range(match.range, in: code),
                   let attrStart = AttributedString.Index(swiftRange.lowerBound, within: result),
                   let attrEnd = AttributedString.Index(swiftRange.upperBound, within: result)
                {
                    result[attrStart ..< attrEnd].foregroundColor = color
                }
            }
        }

        // Strings
        let stringRegex = try? NSRegularExpression(pattern: #""([^"\\]|\\.)*""#)
        applyColor(stringRegex, color: theme.farore)

        // Numbers & SNES hex literals ($7E1C50, #$20, 0xFF)
        let hexRegex = try? NSRegularExpression(pattern: #"(?:#?\$[0-9A-Fa-f]+|\b0x[0-9A-Fa-f]+\b|\b\d+\b)"#)
        applyColor(hexRegex, color: theme.accent)

        if isAsm {
            // Labels (Label: or .local:)
            let labelRegex = try? NSRegularExpression(pattern: #"(?m)^[ \t]*[A-Za-z_.][A-Za-z0-9_.]*:"#)
            applyColor(labelRegex, color: theme.farore)

            // Asar defines (!CHARGE)
            let defineRegex = try? NSRegularExpression(pattern: #"![A-Za-z_][A-Za-z0-9_]*"#)
            applyColor(defineRegex, color: theme.navi)

            // 65816 opcodes (including .b/.w/.l size suffixes)
            let wordRegex = try? NSRegularExpression(pattern: #"\b([A-Za-z]{2,8})(?:\.[bwlBWL])?\b"#)
            if let wordRegex {
                for match in wordRegex.matches(in: code, range: fullRange) {
                    guard match.numberOfRanges >= 2,
                          let opRange = Range(match.range(at: 1), in: code)
                    else { continue }
                    let upper = String(code[opRange]).uppercased()
                    if asmKeywords.contains(upper),
                       let fullMatchRange = Range(match.range, in: code),
                       let attrStart = AttributedString.Index(fullMatchRange.lowerBound, within: result),
                       let attrEnd = AttributedString.Index(fullMatchRange.upperBound, within: result)
                    {
                        result[attrStart ..< attrEnd].foregroundColor = theme.nayru
                    }
                }
            }

            // Semicolon comments override everything inside comment span
            let commentRegex = try? NSRegularExpression(pattern: #";[^\n]*"#)
            applyColor(commentRegex, color: theme.textMuted)
        } else {
            let hashCommentRegex = try? NSRegularExpression(pattern: #"(?m)(?:#|//)[^\n]*"#)
            applyColor(hashCommentRegex, color: theme.textMuted)
        }

        return result
    }
}
