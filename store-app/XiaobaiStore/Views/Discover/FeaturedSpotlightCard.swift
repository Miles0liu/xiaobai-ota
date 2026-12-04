import StoreCore
import SwiftUI

/// Apple App Store Today-inspired Editorial Spotlight Hero Card.
public struct FeaturedSpotlightCard: View {
    public let app: PortalApp
    public let installState: AppInstallState
    public let isPinned: Bool
    public let isInstalling: Bool
    public let onInstallTap: () -> Void

    public init(
        app: PortalApp,
        installState: AppInstallState,
        isPinned: Bool,
        isInstalling: Bool,
        onInstallTap: @escaping () -> Void
    ) {
        self.app = app
        self.installState = installState
        self.isPinned = isPinned
        self.isInstalling = isInstalling
        self.onInstallTap = onInstallTap
    }

    public var body: some View {
        ZStack(alignment: .topTrailing) {
            // Adaptive editorial gradient backdrop
            StoreTheme.spotlightGradient(for: app.resolvedCategory)

            // Soft luminous ambient sphere for depth
            Circle()
                .fill(Color.white.opacity(0.14))
                .frame(width: 210, height: 210)
                .blur(radius: 26)
                .offset(x: 68, y: -64)
                .allowsHitTesting(false)

            VStack(alignment: .leading, spacing: 16) {
                // Top Eyebrow Row
                HStack(spacing: 8) {
                    Label(app.featured ? "精选推荐" : "最新发布", systemImage: app.featured ? "sparkles" : "clock.badge.checkmark")
                        .font(.caption.weight(.bold))
                        .foregroundStyle(.white.opacity(0.95))
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(Color.white.opacity(0.18), in: Capsule())

                    Text(app.resolvedCategory.displayTitle)
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.white.opacity(0.82))

                    Spacer()

                    if isPinned {
                        Image(systemName: "pin.fill")
                            .font(.caption.weight(.bold))
                            .foregroundStyle(.white.opacity(0.9))
                    }
                }

                // Hero Icon + Title + Subtitle
                HStack(alignment: .center, spacing: 16) {
                    AppIconView(app: app, size: 76, shadowRadius: 12)

                    VStack(alignment: .leading, spacing: 5) {
                        Text(app.displayName)
                            .font(.title2.bold())
                            .foregroundStyle(.white)
                            .lineLimit(1)

                        Text(app.effectiveSubtitle)
                            .font(.subheadline)
                            .foregroundStyle(.white.opacity(0.86))
                            .lineLimit(2)
                    }

                    Spacer(minLength: 0)
                }

                // Changelog snippet if present and distinct from subtitle
                if let notes = app.currentRelease?.releaseNotes.trimmingCharacters(in: .whitespacesAndNewlines),
                   !notes.isEmpty,
                   notes != app.subtitle {
                    Text(notes)
                        .font(.footnote)
                        .foregroundStyle(.white.opacity(0.84))
                        .lineLimit(2)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 9)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(Color.black.opacity(0.18), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }

                // Bottom Metadata + Primary Hero CTA
                HStack(alignment: .center, spacing: 12) {
                    if let rel = app.currentRelease {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("v\(rel.version) · Build \(rel.buildNumber)")
                                .font(.caption.weight(.bold))
                                .foregroundStyle(.white.opacity(0.95))

                            Text("\(StoreFormatting.byteSizeString(rel.ipaSizeBytes)) · \(StoreFormatting.relativeDateString(rel.createdAt))")
                                .font(.caption2)
                                .foregroundStyle(.white.opacity(0.76))
                        }
                    } else {
                        Text("即将上线")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.white.opacity(0.82))
                    }

                    Spacer()

                    InstallPillButton(
                        state: installState,
                        isLoading: isInstalling,
                        style: .onDarkHero,
                        action: onInstallTap
                    )
                }
            }
            .padding(20)
        }
        .clipShape(RoundedRectangle(cornerRadius: 24, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 24, style: .continuous)
                .strokeBorder(Color.white.opacity(0.20), lineWidth: 0.75)
        )
        .shadow(color: StoreTheme.accentColor(for: app.resolvedCategory).opacity(0.22), radius: 18, x: 0, y: 10)
    }
}
