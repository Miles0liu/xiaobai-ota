import StoreCore
import SwiftUI

/// Refined Apple App Store List Row optimized for effortless scanning across 20–30+ apps.
public struct AppListRow: View {
    public let app: PortalApp
    public let installState: AppInstallState
    public let isPinned: Bool
    public let showAudienceBadge: Bool
    public let isInstalling: Bool
    public let onInstallTap: () -> Void

    public init(
        app: PortalApp,
        installState: AppInstallState,
        isPinned: Bool,
        showAudienceBadge: Bool,
        isInstalling: Bool,
        onInstallTap: @escaping () -> Void
    ) {
        self.app = app
        self.installState = installState
        self.isPinned = isPinned
        self.showAudienceBadge = showAudienceBadge
        self.isInstalling = isInstalling
        self.onInstallTap = onInstallTap
    }

    public var body: some View {
        HStack(alignment: .center, spacing: 14) {
            AppIconView(app: app, size: 62)

            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 5) {
                    Text(app.displayName)
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(1)

                    if isPinned {
                        Image(systemName: "pin.fill")
                            .font(.system(size: 10, weight: .bold))
                            .foregroundStyle(.orange)
                    }

                    if showAudienceBadge && app.audience == .ownerOnly {
                        Image(systemName: "lock.fill")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(.purple)
                    }
                }

                Text(app.effectiveSubtitle)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)

                metaCaption
            }

            Spacer(minLength: 6)

            InstallPillButton(
                state: installState,
                isLoading: isInstalling,
                style: .standard,
                action: onInstallTap
            )
        }
        .padding(.vertical, 8)
        .contentShape(Rectangle())
    }

    private var metaCaption: some View {
        HStack(spacing: 5) {
            if let rel = app.currentRelease {
                Text("v\(rel.version) · B\(rel.buildNumber)")
                    .font(.caption2.weight(.medium))
                    .foregroundStyle(.secondary)

                Text("·")
                    .font(.caption2)
                    .foregroundStyle(.quaternary)

                Text(StoreFormatting.byteSizeString(rel.ipaSizeBytes))
                    .font(.caption2)
                    .foregroundStyle(.tertiary)

                if !rel.createdAt.isEmpty {
                    Text("·")
                        .font(.caption2)
                        .foregroundStyle(.quaternary)
                    Text(StoreFormatting.relativeDateString(rel.createdAt))
                        .font(.caption2)
                        .foregroundStyle(.tertiary)
                }
            } else {
                Text("暂未发布版本")
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
            }
        }
        .lineLimit(1)
    }
}

/// Compact 2-Column Grid Card designed for rapid visual scanning when managing 20–30+ family apps.
public struct AppGridCard: View {
    public let app: PortalApp
    public let installState: AppInstallState
    public let isPinned: Bool
    public let showAudienceBadge: Bool
    public let isInstalling: Bool
    public let onPinTap: () -> Void
    public let onInstallTap: () -> Void

    public init(
        app: PortalApp,
        installState: AppInstallState,
        isPinned: Bool,
        showAudienceBadge: Bool,
        isInstalling: Bool,
        onPinTap: @escaping () -> Void,
        onInstallTap: @escaping () -> Void
    ) {
        self.app = app
        self.installState = installState
        self.isPinned = isPinned
        self.showAudienceBadge = showAudienceBadge
        self.isInstalling = isInstalling
        self.onPinTap = onPinTap
        self.onInstallTap = onInstallTap
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top) {
                AppIconView(app: app, size: 58)

                Spacer()

                VStack(alignment: .trailing, spacing: 6) {
                    Button(action: onPinTap) {
                        Image(systemName: isPinned ? "pin.fill" : "pin")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(isPinned ? .orange : .secondary.opacity(0.6))
                            .frame(width: 28, height: 28)
                            .background(Color(.tertiarySystemGroupedBackground), in: Circle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(isPinned ? "取消置顶" : "置顶应用")

                    if showAudienceBadge && app.audience == .ownerOnly {
                        Image(systemName: "lock.fill")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(.purple)
                    }
                }
            }

            VStack(alignment: .leading, spacing: 3) {
                Text(app.displayName)
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(.primary)
                    .lineLimit(1)

                Text(app.effectiveSubtitle)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }

            if let rel = app.currentRelease {
                HStack(spacing: 4) {
                    Text("B\(rel.buildNumber)")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(StoreTheme.accentColor(for: app.resolvedCategory))
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(StoreTheme.accentColor(for: app.resolvedCategory).opacity(0.12), in: Capsule())

                    Text(StoreFormatting.byteSizeString(rel.ipaSizeBytes))
                        .font(.caption2)
                        .foregroundStyle(.tertiary)
                        .lineLimit(1)
                }
            } else {
                Text("未发布")
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
            }

            InstallPillButton(
                state: installState,
                isLoading: isInstalling,
                style: .standard,
                action: onInstallTap
            )
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.05), lineWidth: 0.75)
        )
    }
}
