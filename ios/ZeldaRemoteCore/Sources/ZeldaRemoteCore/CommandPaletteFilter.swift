import Foundation

/// Matching for the Cmd+K command palette. Every whitespace-separated query token must
/// appear in the item's searchable text (case-insensitive). Results keep their original order.
public enum CommandPaletteFilter {
    public static func filter<T>(
        _ items: [T],
        query: String,
        searchableText: (T) -> String
    ) -> [T] {
        let tokens = query
            .lowercased()
            .split(whereSeparator: { $0.isWhitespace })
            .map(String.init)
        guard !tokens.isEmpty else { return items }
        return items.filter { item in
            let haystack = searchableText(item).lowercased()
            return tokens.allSatisfy { haystack.contains($0) }
        }
    }
}
