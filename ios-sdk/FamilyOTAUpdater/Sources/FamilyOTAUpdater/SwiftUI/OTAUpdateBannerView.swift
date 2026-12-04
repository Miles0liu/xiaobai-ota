#if canImport(SwiftUI)
import SwiftUI

/// Compact, warm, dismissible in-app banner that automatically hides when no update is pending.
public struct OTAUpdateBannerView: View {
    @ObservedObject private var updater: FamilyOTAUpdater
    private let onTapUpgrade: ((OTAUpdateInfo) -> Void)?

    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var isOpeningInstaller = false

    /// Creates a compact update banner observing `updater`.
    ///
    /// - Parameters:
    ///   - updater: The shared `FamilyOTAUpdater` instance.
    ///   - onTapUpgrade: Optional override when tapping "立即升级" (e.g. to open a custom sheet).
    ///     When `nil`, tapping "立即升级" calls `updater.startInstall(_:)` directly.
    public init(
        updater: FamilyOTAUpdater,
        onTapUpgrade: ((OTAUpdateInfo) -> Void)? = nil
    ) {
        self.updater = updater
        self.onTapUpgrade = onTapUpgrade
    }

    public var body: some View {
        Group {
            if let update = updater.availableUpdate {
                bannerCard(for: update)
                    .transition(reduceMotion ? .opacity : .opacity.combined(with: .move(edge: .top)))
            }
        }
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.25), value: updater.availableUpdate)
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.2), value: updater.didRequestInstall)
    }

    private func bannerCard(for update: OTAUpdateInfo) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: "sparkles")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(.white)
                    .frame(width: 32, height: 32)
                    .background(
                        Circle()
                            .fill(
                                LinearGradient(
                                    colors: [
                                        Color(red: 1.0, green: 0.58, blue: 0.30),
                                        Color(red: 0.95, green: 0.40, blue: 0.32),
                                    ],
                                    startPoint: .topLeading,
                                    endPoint: .bottomTrailing
                                )
                            )
                    )

                VStack(alignment: .leading, spacing: 2) {
                    Text(OTAUpdateFormatting.versionHeadline(for: update))
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(1)

                    Text(subtitle(for: update))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }

                Spacer(minLength: 4)

                Button {
                    if let onTapUpgrade {
                        onTapUpgrade(update)
                    } else {
                        triggerInstall(update)
                    }
                } label: {
                    Text(OTAUpdateFormatting.installButtonTitle)
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .background(
                            Capsule()
                                .fill(Color(red: 0.95, green: 0.42, blue: 0.31))
                        )
                }
                .buttonStyle(.plain)
                .disabled(isOpeningInstaller)

                if !update.forceUpdate {
                    Button {
                        updater.dismiss(update)
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundStyle(.secondary)
                            .frame(width: 24, height: 24)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(OTAUpdateFormatting.dismissButtonTitle)
                }
            }

            if updater.didRequestInstall {
                Text(OTAUpdateFormatting.postTapInstallHint)
                    .font(.caption)
                    .foregroundStyle(Color(red: 0.85, green: 0.40, blue: 0.16))
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(
                    colorScheme == .dark
                        ? Color(red: 0.18, green: 0.16, blue: 0.15)
                        : Color(red: 1.0, green: 0.97, blue: 0.92)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .strokeBorder(
                            colorScheme == .dark
                                ? Color.white.opacity(0.10)
                                : Color(red: 0.96, green: 0.84, blue: 0.72),
                            lineWidth: 1
                        )
                )
                .shadow(color: Color.black.opacity(colorScheme == .dark ? 0.25 : 0.08), radius: 8, y: 3)
        )
    }

    private func subtitle(for update: OTAUpdateInfo) -> String {
        let notes = update.releaseNotes.trimmingCharacters(in: .whitespacesAndNewlines)
        if notes.isEmpty {
            return "\(OTAUpdateFormatting.saveAssuranceBadge) · 点击原地更新"
        }
        return "\(OTAUpdateFormatting.saveAssuranceBadge) · \(notes)"
    }

    private func triggerInstall(_ update: OTAUpdateInfo) {
        guard !isOpeningInstaller else { return }
        isOpeningInstaller = true
        Task {
            _ = await updater.startInstall(update)
            isOpeningInstaller = false
        }
    }
}
#endif
