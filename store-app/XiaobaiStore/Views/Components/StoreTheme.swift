import StoreCore
import SwiftUI

public enum StoreTheme {
    public static func accentColor(for category: StoreCategory) -> Color {
        switch category {
        case .game: return Color(red: 0.96, green: 0.36, blue: 0.44)
        case .productivity: return Color(red: 0.16, green: 0.48, blue: 0.98)
        case .media: return Color(red: 0.56, green: 0.33, blue: 0.96)
        case .utility: return Color(red: 0.08, green: 0.62, blue: 0.78)
        case .life: return Color(red: 0.14, green: 0.70, blue: 0.45)
        case .other: return Color(red: 0.34, green: 0.46, blue: 0.92)
        }
    }

    public static func spotlightGradient(for category: StoreCategory) -> LinearGradient {
        let colors: [Color]
        switch category {
        case .game:
            colors = [
                Color(red: 0.94, green: 0.33, blue: 0.42),
                Color(red: 0.62, green: 0.22, blue: 0.74),
                Color(red: 0.24, green: 0.18, blue: 0.54),
            ]
        case .productivity:
            colors = [
                Color(red: 0.12, green: 0.54, blue: 0.98),
                Color(red: 0.14, green: 0.36, blue: 0.86),
                Color(red: 0.11, green: 0.20, blue: 0.52),
            ]
        case .media:
            colors = [
                Color(red: 0.68, green: 0.28, blue: 0.95),
                Color(red: 0.38, green: 0.22, blue: 0.82),
                Color(red: 0.16, green: 0.14, blue: 0.46),
            ]
        case .utility:
            colors = [
                Color(red: 0.06, green: 0.64, blue: 0.82),
                Color(red: 0.10, green: 0.42, blue: 0.78),
                Color(red: 0.09, green: 0.22, blue: 0.46),
            ]
        case .life:
            colors = [
                Color(red: 0.12, green: 0.72, blue: 0.48),
                Color(red: 0.08, green: 0.50, blue: 0.54),
                Color(red: 0.08, green: 0.28, blue: 0.38),
            ]
        case .other:
            colors = [
                Color(red: 0.18, green: 0.48, blue: 0.96),
                Color(red: 0.25, green: 0.30, blue: 0.80),
                Color(red: 0.14, green: 0.16, blue: 0.44),
            ]
        }
        return LinearGradient(colors: colors, startPoint: .topLeading, endPoint: .bottomTrailing)
    }

    public static func severityColor(_ severity: HealthSeverity) -> Color {
        switch severity {
        case .ok: return .green
        case .warning: return .orange
        case .critical: return .red
        }
    }

    public static func channelColor(_ channel: OTAChannel?) -> Color {
        switch channel {
        case .lan: return .green
        case .tailscale: return .teal
        case .ipv6: return .blue
        case .frp: return .indigo
        case nil: return .orange
        }
    }
}
