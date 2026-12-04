import StoreCore
import SwiftUI
import UIKit

/// Apple App Store-crafted App Detail Page with metadata strip, save-data trust banner,
/// release notes, and historical release browser (including Owner LAN/Tailscale rollback).
public struct AppDetailView: View {
    public let app: PortalApp
    @Bindable var state: StoreAppState

    @State private var rollbackCandidate: ReleaseHistoryItem?

    public init(app: PortalApp, state: StoreAppState) {
        self.app = app
        self.state = state
    }

    /// Always resolves the freshest version of `app` from live catalog state.
    private var liveApp: PortalApp {
        state.apps.first(where: { $0.slug == app.slug }) ?? app
    }

    private var installState: AppInstallState {
        state.installState(for: liveApp)
    }

    private var isPinned: Bool {
        state.isPinned(liveApp.slug)
    }

    private var releases: [ReleaseHistoryItem] {
        state.releasesBySlug[liveApp.slug] ?? []
    }

    private var isLoadingReleases: Bool {
        state.loadingReleasesSlugs.contains(liveApp.slug)
    }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                heroHeaderSection
                actionButtonsSection
                saveDataTrustBanner
                metadataStripSection
                releaseNotesSection
                historicalReleasesSection
                appTechnicalInfoSection
            }
            .padding(.horizontal, 18)
            .padding(.top, 10)
            .padding(.bottom, 32)
        }
        .background(Color(.systemGroupedBackground))
        .navigationTitle(liveApp.displayName)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    state.togglePin(liveApp)
                } label: {
                    Image(systemName: isPinned ? "pin.fill" : "pin")
                        .foregroundStyle(isPinned ? .orange : .accentColor)
                }
                .accessibilityLabel(isPinned ? "取消置顶" : "置顶此应用")
            }
        }
        .task(id: liveApp.slug) {
            await state.loadReleases(for: liveApp.slug)
        }
        .refreshable {
            await state.refreshApps(silent: true)
            await state.loadReleases(for: liveApp.slug, force: true)
        }
        .confirmationDialog(
            "确认回滚线上版本？",
            isPresented: Binding(
                get: { rollbackCandidate != nil },
                set: { if !$0 { rollbackCandidate = nil } }
            ),
            titleVisibility: .visible
        ) {
            if let candidate = rollbackCandidate {
                Button("回滚到 v\(candidate.version) (Build \(candidate.buildNumber))", role: .destructive) {
                    let target = candidate
                    rollbackCandidate = nil
                    Task {
                        await state.rollbackApp(liveApp, to: target)
                    }
                }
            }
            Button("取消", role: .cancel) {
                rollbackCandidate = nil
            }
        } message: {
            if let candidate = rollbackCandidate {
                Text("将把「\(liveApp.displayName)」当前线上生效版本原子切换至 v\(candidate.version) (Build \(candidate.buildNumber))。不会删除历史安装包，也不影响设备本地存档。")
            }
        }
    }

    // MARK: - Hero Header

    private var heroHeaderSection: some View {
        HStack(alignment: .center, spacing: 18) {
            AppIconView(app: liveApp, size: 88, shadowRadius: 10)

            VStack(alignment: .leading, spacing: 6) {
                Text(liveApp.displayName)
                    .font(.title2.bold())
                    .foregroundStyle(.primary)

                Text(liveApp.effectiveSubtitle)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)

                HStack(spacing: 6) {
                    Label(liveApp.resolvedCategory.displayTitle, systemImage: liveApp.resolvedCategory.symbolName)
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(StoreTheme.accentColor(for: liveApp.resolvedCategory))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(
                            StoreTheme.accentColor(for: liveApp.resolvedCategory).opacity(0.12),
                            in: Capsule()
                        )

                    if state.currentRole.isOwner {
                        Text(liveApp.audience.displayTitle)
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(liveApp.audience == .ownerOnly ? .purple : .secondary)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(
                                (liveApp.audience == .ownerOnly ? Color.purple : Color.secondary).opacity(0.12),
                                in: Capsule()
                            )
                    }
                }
            }

            Spacer(minLength: 0)
        }
    }

    // MARK: - Primary CTA + Optional Open App

    private var actionButtonsSection: some View {
        let isInstalling = state.installingSlug == liveApp.slug

        return VStack(spacing: 10) {
            Button {
                Task { await state.installApp(liveApp) }
            } label: {
                HStack(spacing: 8) {
                    if isInstalling {
                        ProgressView()
                            .tint(.white)
                    } else {
                        Image(systemName: installState.isUpdateAvailable ? "arrow.down.circle.fill" : "square.and.arrow.down.fill")
                    }
                    Text(isInstalling ? "正在签发高速安装链接…" : installState.detailCTATitle)
                        .font(.body.weight(.bold))
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 14)
            }
            .buttonStyle(.borderedProminent)
            .clipShape(Capsule())
            .disabled(installState == .noRelease || isInstalling)

            if state.canOpenApp(liveApp) {
                Button {
                    state.openInstalledApp(liveApp)
                } label: {
                    Label("打开应用", systemImage: "arrow.up.forward.app.fill")
                        .font(.subheadline.weight(.semibold))
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 11)
                }
                .buttonStyle(.bordered)
                .clipShape(Capsule())
            }
        }
    }

    // MARK: - Emerald Save-Data Trust Banner

    private var saveDataTrustBanner: some View {
        HStack(spacing: 10) {
            Image(systemName: "checkmark.shield.fill")
                .font(.title3)
                .foregroundStyle(.green)

            VStack(alignment: .leading, spacing: 2) {
                Text("原位覆盖安装 · 本地数据与存档 100% 保留")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(.primary)
                Text("同签名证书直接升级，无需卸载旧版，请放心更新。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
        .background(Color.green.opacity(0.11), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(Color.green.opacity(0.20), lineWidth: 0.75)
        )
    }

    // MARK: - Horizontal App Store Metadata Strip

    @ViewBuilder
    private var metadataStripSection: some View {
        if let rel = liveApp.currentRelease {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 0) {
                    metaCell(title: "版本", value: "v\(rel.version)")
                    verticalDivider
                    metaCell(title: "Build", value: "#\(rel.buildNumber)")
                    verticalDivider
                    metaCell(title: "体积", value: StoreFormatting.byteSizeString(rel.ipaSizeBytes))
                    verticalDivider
                    metaCell(title: "签名方式", value: rel.signingMethodDisplayName)
                    verticalDivider
                    metaCell(title: "发布时间", value: StoreFormatting.relativeDateString(rel.createdAt))
                }
                .padding(.vertical, 12)
            }
            .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        }
    }

    private func metaCell(title: String, value: String) -> some View {
        VStack(spacing: 4) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(.tertiary)
            Text(value)
                .font(.subheadline.weight(.bold))
                .foregroundStyle(.primary)
                .lineLimit(1)
        }
        .frame(minWidth: 84)
        .padding(.horizontal, 10)
    }

    private var verticalDivider: some View {
        Rectangle()
            .fill(Color.primary.opacity(0.10))
            .frame(width: 0.75, height: 28)
    }

    // MARK: - Release Notes

    private var releaseNotesSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("本次更新内容")
                    .font(.headline)
                Spacer()
                if let createdAt = liveApp.currentRelease?.createdAt, !createdAt.isEmpty {
                    Text(StoreFormatting.fullDateTimeString(createdAt))
                        .font(.caption)
                        .foregroundStyle(.tertiary)
                }
            }

            let notes = liveApp.currentRelease?.releaseNotes.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            Text(notes.isEmpty ? "常规功能优化与体验提升。" : notes)
                .font(.subheadline)
                .foregroundStyle(.primary.opacity(0.88))
                .lineSpacing(4)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(16)
                .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        }
    }

    // MARK: - Historical Releases

    private var historicalReleasesSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("历史版本")
                    .font(.headline)
                Spacer()
                if isLoadingReleases {
                    ProgressView()
                        .controlSize(.small)
                } else {
                    Button {
                        Task { await state.loadReleases(for: liveApp.slug, force: true) }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(.caption.weight(.semibold))
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(.secondary)
                }
            }

            if releases.isEmpty && !isLoadingReleases {
                Text("暂无更多历史发布记录。")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 18, style: .continuous))
            } else {
                VStack(spacing: 10) {
                    ForEach(releases) { rel in
                        historyReleaseCard(rel)
                    }
                }
            }
        }
    }

    private func historyReleaseCard(_ rel: ReleaseHistoryItem) -> some View {
        let isRollingBack = state.rollingBackReleaseId == rel.releaseId

        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 8) {
                Text("v\(rel.version) · Build \(rel.buildNumber)")
                    .font(.subheadline.weight(.bold))

                if rel.isCurrent {
                    Text("当前线上")
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(.green)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(Color.green.opacity(0.14), in: Capsule())
                }

                if rel.revoked {
                    Text("已撤销")
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(.red)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(Color.red.opacity(0.14), in: Capsule())
                }

                if rel.channel.lowercased() != "stable" && !rel.channel.isEmpty {
                    Text(rel.channel.uppercased())
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(.orange)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(Color.orange.opacity(0.14), in: Capsule())
                }

                Spacer()
            }

            HStack(spacing: 6) {
                Text(StoreFormatting.fullDateTimeString(rel.createdAt))
                Text("·")
                Text(StoreFormatting.byteSizeString(rel.ipaSizeBytes))
                Text("·")
                Text(rel.signingMethodDisplayName)
            }
            .font(.caption)
            .foregroundStyle(.secondary)

            if !rel.releaseNotes.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                Text(rel.releaseNotes)
                    .font(.footnote)
                    .foregroundStyle(.primary.opacity(0.82))
                    .fixedSize(horizontal: false, vertical: true)
            }

            if !rel.revoked {
                HStack(spacing: 10) {
                    Button {
                        Task { await state.installApp(liveApp, specificRelease: rel) }
                    } label: {
                        Label("安装此版本", systemImage: "arrow.down.circle")
                            .font(.caption.weight(.semibold))
                            .padding(.horizontal, 12)
                            .padding(.vertical, 7)
                    }
                    .buttonStyle(.bordered)
                    .clipShape(Capsule())
                    .disabled(state.installingSlug != nil)

                    if state.currentRole.isOwner && !rel.isCurrent {
                        Button(role: .destructive) {
                            Haptics.warning()
                            rollbackCandidate = rel
                        } label: {
                            HStack(spacing: 4) {
                                if isRollingBack {
                                    ProgressView()
                                        .controlSize(.mini)
                                } else {
                                    Image(systemName: "arrow.uturn.backward")
                                }
                                Text("回滚到此版本")
                            }
                            .font(.caption.weight(.semibold))
                            .padding(.horizontal, 12)
                            .padding(.vertical, 7)
                        }
                        .buttonStyle(.bordered)
                        .tint(.red)
                        .clipShape(Capsule())
                        .disabled(isRollingBack)
                    }

                    Spacer()
                }
                .padding(.top, 2)
            }
        }
        .padding(15)
        .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 18, style: .continuous))
    }

    // MARK: - Technical Info & Local Record Sync

    private var appTechnicalInfoSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("应用信息")
                .font(.headline)

            VStack(spacing: 0) {
                infoRow(label: "标识 (Slug)", value: liveApp.slug)
                Divider().padding(.leading, 16)
                infoRow(label: "Bundle ID", value: liveApp.bundleId)
                Divider().padding(.leading, 16)
                infoRow(label: "本地跟踪状态", value: trackedStatusText)
            }
            .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 18, style: .continuous))

            if liveApp.currentRelease != nil,
               liveApp.bundleId.lowercased() != state.storeBundleId.lowercased() {
                Button {
                    state.markCurrentInstalled(liveApp)
                } label: {
                    Label("标记当前版本为已安装", systemImage: "checkmark.circle")
                        .font(.footnote.weight(.semibold))
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 10)
                }
                .buttonStyle(.bordered)
                .clipShape(Capsule())
            }
        }
    }

    private func infoRow(label: String, value: String) -> some View {
        HStack {
            Text(label)
                .font(.subheadline)
                .foregroundStyle(.secondary)
            Spacer()
            Text(value)
                .font(.subheadline.monospaced())
                .foregroundStyle(.primary)
                .lineLimit(1)
                .truncationMode(.middle)
                .textSelection(.enabled)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
    }

    private var trackedStatusText: String {
        switch installState {
        case .noRelease: return "暂无发布版本"
        case .notInstalled: return "尚未记录安装"
        case .updateAvailable(let installed, let latest): return "已装 B\(installed)（可升 B\(latest)）"
        case .upToDate(let installed): return "已是最新 (Build \(installed))"
        }
    }
}
