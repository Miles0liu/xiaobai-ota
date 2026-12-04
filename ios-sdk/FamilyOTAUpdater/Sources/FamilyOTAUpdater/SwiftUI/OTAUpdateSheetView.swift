#if canImport(SwiftUI)
import SwiftUI

/// Warm, jargon-free update sheet shared by `.otaUpdateAlert(updater:)` and `OTAUpdatePresenter`.
public struct OTAUpdateSheetView: View {
    @ObservedObject private var updater: FamilyOTAUpdater
    private let update: OTAUpdateInfo
    private let onClose: @MainActor () -> Void

    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var isOpeningInstaller = false

    public init(
        updater: FamilyOTAUpdater,
        update: OTAUpdateInfo,
        onClose: @escaping @MainActor () -> Void
    ) {
        self.updater = updater
        self.update = update
        self.onClose = onClose
    }

    public var body: some View {
        ScrollView {
            VStack(spacing: 18) {
                headerSection
                assuranceRow
                changelogCard
                actionSection
            }
            .padding(.horizontal, 22)
            .padding(.top, 24)
            .padding(.bottom, 28)
        }
        .background(sheetBackground.ignoresSafeArea())
    }

    private var headerSection: some View {
        VStack(spacing: 10) {
            ZStack {
                Circle()
                    .fill(
                        LinearGradient(
                            colors: [
                                Color(red: 1.0, green: 0.62, blue: 0.34),
                                Color(red: 0.96, green: 0.43, blue: 0.34),
                            ],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                    )
                    .frame(width: 56, height: 56)
                    .shadow(color: Color(red: 0.96, green: 0.43, blue: 0.34).opacity(0.28), radius: 10, y: 4)

                Image(systemName: updater.didRequestInstall ? "checkmark.circle.fill" : "arrow.down.circle.fill")
                    .font(.system(size: 28, weight: .semibold))
                    .foregroundStyle(.white)
            }

            if !update.displayName.isEmpty {
                Text(update.displayName)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(.secondary)
            }

            Text(OTAUpdateFormatting.versionHeadline(for: update))
                .font(.title3.weight(.bold))
                .multilineTextAlignment(.center)
                .foregroundStyle(.primary)
        }
    }

    private var assuranceRow: some View {
        HStack(spacing: 8) {
            Label(OTAUpdateFormatting.saveAssuranceBadge, systemImage: "checkmark.shield.fill")
                .font(.caption.weight(.semibold))
                .foregroundStyle(Color(red: 0.14, green: 0.56, blue: 0.34))
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(
                    Capsule()
                        .fill(Color(red: 0.16, green: 0.68, blue: 0.40).opacity(colorScheme == .dark ? 0.22 : 0.13))
                )

            if let sizeText = OTAUpdateFormatting.formattedFileSize(update.ipaSizeBytes) {
                Label(sizeText, systemImage: "shippingbox.fill")
                    .font(.caption.weight(.medium))
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(
                        Capsule()
                            .fill(Color.secondary.opacity(colorScheme == .dark ? 0.20 : 0.10))
                    )
            }
        }
    }

    private var changelogCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("更新内容")
                .font(.footnote.weight(.semibold))
                .foregroundStyle(.secondary)

            Text(OTAUpdateFormatting.normalizedReleaseNotes(for: update))
                .font(.body)
                .foregroundStyle(.primary)
                .fixedSize(horizontal: false, vertical: true)

            Divider()
                .opacity(0.5)

            Text(OTAUpdateFormatting.saveAssuranceDetail)
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(16)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(cardBackground)
                .overlay(
                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                        .strokeBorder(cardBorder, lineWidth: 1)
                )
        )
    }

    private var actionSection: some View {
        VStack(spacing: 12) {
            if updater.didRequestInstall {
                VStack(spacing: 10) {
                    HStack(alignment: .top, spacing: 10) {
                        Image(systemName: "hand.tap.fill")
                            .font(.system(size: 18, weight: .semibold))
                            .foregroundStyle(Color(red: 0.90, green: 0.45, blue: 0.18))
                            .padding(.top, 2)

                        Text(OTAUpdateFormatting.postTapInstallHint)
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(.primary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(14)
                    .background(
                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                            .fill(Color(red: 1.0, green: 0.62, blue: 0.34).opacity(colorScheme == .dark ? 0.20 : 0.14))
                    )

                    Button {
                        triggerInstall()
                    } label: {
                        Text(OTAUpdateFormatting.retryInstallButtonTitle)
                            .font(.subheadline.weight(.semibold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 12)
                    }
                    .buttonStyle(.bordered)
                    .tint(Color(red: 0.92, green: 0.44, blue: 0.28))
                    .disabled(isOpeningInstaller)

                    if !update.forceUpdate {
                        Button {
                            onClose()
                        } label: {
                            Text(OTAUpdateFormatting.doneButtonTitle)
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(.secondary)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 8)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .transition(reduceMotion ? .opacity : .opacity.combined(with: .move(edge: .bottom)))
            } else {
                Button {
                    triggerInstall()
                } label: {
                    HStack(spacing: 8) {
                        if isOpeningInstaller {
                            ProgressView()
                                .tint(.white)
                        } else {
                            Image(systemName: "arrow.down.circle.fill")
                        }
                        Text(OTAUpdateFormatting.installButtonTitle)
                            .font(.headline.weight(.semibold))
                    }
                    .foregroundStyle(.white)
                    .frame(maxWidth: .infinity)
                    .frame(height: 50)
                    .background(
                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                            .fill(
                                LinearGradient(
                                    colors: [
                                        Color(red: 1.0, green: 0.56, blue: 0.30),
                                        Color(red: 0.95, green: 0.39, blue: 0.31),
                                    ],
                                    startPoint: .leading,
                                    endPoint: .trailing
                                )
                            )
                    )
                }
                .buttonStyle(.plain)
                .disabled(isOpeningInstaller)

                if !update.forceUpdate {
                    Button {
                        updater.dismiss(update)
                        onClose()
                    } label: {
                        Text(OTAUpdateFormatting.dismissButtonTitle)
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 10)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.22), value: updater.didRequestInstall)
    }

    private func triggerInstall() {
        guard !isOpeningInstaller else { return }
        isOpeningInstaller = true
        Task {
            _ = await updater.startInstall(update)
            isOpeningInstaller = false
        }
    }

    private var sheetBackground: Color {
        colorScheme == .dark
            ? Color(red: 0.11, green: 0.11, blue: 0.12)
            : Color(red: 0.99, green: 0.97, blue: 0.94)
    }

    private var cardBackground: Color {
        colorScheme == .dark
            ? Color(red: 0.16, green: 0.16, blue: 0.18)
            : Color.white
    }

    private var cardBorder: Color {
        colorScheme == .dark
            ? Color.white.opacity(0.08)
            : Color(red: 0.94, green: 0.87, blue: 0.78)
    }
}
#endif
