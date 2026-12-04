import StoreCore
import SwiftUI

/// Authentic Apple App Store capsule action pill (`更新` / `获取` / `重装`) with tactile haptics.
public struct InstallPillButton: View {
    public enum VisualStyle {
        case standard
        case onDarkHero
    }

    public let state: AppInstallState
    public let isLoading: Bool
    public var style: VisualStyle = .standard
    public let action: () -> Void

    public init(
        state: AppInstallState,
        isLoading: Bool,
        style: VisualStyle = .standard,
        action: @escaping () -> Void
    ) {
        self.state = state
        self.isLoading = isLoading
        self.style = style
        self.action = action
    }

    public var body: some View {
        Button {
            guard state != .noRelease && !isLoading else { return }
            action()
        } label: {
            Group {
                if isLoading {
                    ProgressView()
                        .controlSize(.small)
                        .tint(foregroundColor)
                } else {
                    Text(state.ctaTitle)
                        .font(.system(size: 14, weight: .bold))
                        .lineLimit(1)
                }
            }
            .foregroundStyle(foregroundColor)
            .frame(minWidth: 72, minHeight: 32)
            .padding(.horizontal, 12)
            .background(backgroundView)
            .clipShape(Capsule())
        }
        .buttonStyle(.plain)
        .disabled(state == .noRelease || isLoading)
        .accessibilityLabel(state.ctaTitle)
    }

    private var foregroundColor: Color {
        switch style {
        case .onDarkHero:
            switch state {
            case .updateAvailable, .notInstalled:
                return Color(red: 0.08, green: 0.42, blue: 0.94)
            case .upToDate, .noRelease:
                return .white
            }
        case .standard:
            switch state {
            case .updateAvailable:
                return .white
            case .notInstalled:
                return .accentColor
            case .upToDate:
                return .secondary
            case .noRelease:
                return .secondary.opacity(0.6)
            }
        }
    }

    @ViewBuilder
    private var backgroundView: some View {
        switch style {
        case .onDarkHero:
            switch state {
            case .updateAvailable, .notInstalled:
                Color.white.opacity(0.96)
            case .upToDate, .noRelease:
                Color.white.opacity(0.22)
            }
        case .standard:
            switch state {
            case .updateAvailable:
                Color.accentColor
            case .notInstalled:
                Color.accentColor.opacity(0.14)
            case .upToDate:
                Color(.secondarySystemFill)
            case .noRelease:
                Color(.tertiarySystemFill)
            }
        }
    }
}
