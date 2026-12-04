import FamilyOTAUpdater
import StoreCore
import SwiftUI

/// Tab 2: 「更新」 — Tracks local build state, surfaces Store self-updates, expandable release notes,
/// save-safety trust pills, and 1-tap sync for previously Xcode-installed apps.
public struct UpdatesView: View {
    @Bindable var state: StoreAppState
    @State private var expandedSlugs: Set<String> = []

    public init(state: StoreAppState) {
        self.state = state
    }

    public var body: some View {
        NavigationStack {
            List {
                // 1. Store Self-Update Card (from FamilyOTAUpdater SDK)
                if let selfUpdate = state.selfUpdateAvailable {
                    Section {
                        storeSelfUpdateCard(selfUpdate)
                            .listRowInsets(EdgeInsets(top: 6, leading: 16, bottom: 6, trailing: 16))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                }

                // 2. Pending Updates
                let pending = state.pendingUpdateApps
                if !pending.isEmpty {
                    Section {
                        ForEach(pending) { app in
                            pendingUpdateRow(app)
                                .listRowInsets(EdgeInsets(top: 12, leading: 16, bottom: 12, trailing: 16))
                        }
                    } header: {
                        HStack {
                            Text("待更新 (\(pending.count))")
                                .font(.footnote.weight(.semibold))
                                .textCase(nil)
                            Spacer()
                            Label("存档自动保留", systemImage: "checkmark.shield.fill")
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(.green)
                                .textCase(nil)
                        }
                    }
                } else if state.selfUpdateAvailable == nil && !state.apps.isEmpty {
                    Section {
                        allUpToDateBanner
                            .listRowInsets(EdgeInsets(top: 10, leading: 16, bottom: 10, trailing: 16))
                            .listRowBackground(Color.clear)
                            .listRowSeparator(.hidden)
                    }
                }

                // 3. Up-to-Date / Installed History
                let upToDate = state.upToDateApps
                if !upToDate.isEmpty {
                    Section {
                        ForEach(upToDate) { app in
                            upToDateRow(app)
                                .listRowInsets(EdgeInsets(top: 10, leading: 16, bottom: 10, trailing: 16))
                        }
                    } header: {
                        Text("已是最新 (\(upToDate.count))")
                            .font(.footnote.weight(.semibold))
                            .textCase(nil)
                    }
                }

                // 4. Untracked / Previously Xcode-Installed Apps
                let untracked = state.untrackedApps
                if !untracked.isEmpty {
                    Section {
                        ForEach(untracked) { app in
                            untrackedRow(app)
                                .listRowInsets(EdgeInsets(top: 10, leading: 16, bottom: 10, trailing: 16))
                        }
                    } header: {
                        Text("未跟踪安装状态 (\(untracked.count))")
                            .font(.footnote.weight(.semibold))
                            .textCase(nil)
                    } footer: {
                        Text("若手机此前已通过 Xcode 安装过这些应用，轻点「标记已装」即可同步当前版本号，后续发新包会自动提醒更新。")
                            .font(.caption)
                    }
                }
            }
            .listStyle(.insetGrouped)
            .navigationTitle("更新")
            .navigationBarTitleDisplayMode(.large)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        Task {
                            await state.refreshApps(silent: false)
                            await state.checkSelfUpdate(force: true)
                        }
                    } label: {
                        if state.isLoadingApps || state.isCheckingSelfUpdate {
                            ProgressView()
                                .controlSize(.small)
                        } else {
                            Image(systemName: "arrow.clockwise")
                        }
                    }
                    .accessibilityLabel("检查所有应用与商店更新")
                }
            }
            .refreshable {
                await state.refreshApps(silent: false)
                await state.checkSelfUpdate(force: false)
            }
            .navigationDestination(for: PortalApp.self) { app in
                AppDetailView(app: app, state: state)
            }
        }
    }

    // MARK: - Store Self-Update Card

    private func storeSelfUpdateCard(_ update: OTAUpdateInfo) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                ZStack {
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .fill(Color.white.opacity(0.22))
                        .frame(width: 50, height: 50)
                    Image(systemName: "sparkles")
                        .font(.title2.weight(.semibold))
                        .foregroundStyle(.white)
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text("小白商店有新版本")
                        .font(.headline.bold())
                        .foregroundStyle(.white)
                    Text("v\(update.latestVersion) (Build \(update.latestBuild)) · \(StoreFormatting.byteSizeString(update.ipaSizeBytes))")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(.white.opacity(0.86))
                }

                Spacer()

                Button {
                    Task { await state.installSelfUpdate() }
                } label: {
                    Text("更新")
                        .font(.subheadline.bold())
                        .foregroundStyle(Color.accentColor)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 7)
                        .background(.white, in: Capsule())
                }
                .buttonStyle(.plain)
            }

            if !update.releaseNotes.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                Text(update.releaseNotes)
                    .font(.footnote)
                    .foregroundStyle(.white.opacity(0.9))
                    .lineLimit(3)
            }
        }
        .padding(16)
        .background(
            LinearGradient(
                colors: [Color(red: 0.10, green: 0.50, blue: 0.98), Color(red: 0.16, green: 0.28, blue: 0.84)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            ),
            in: RoundedRectangle(cornerRadius: 20, style: .continuous)
        )
        .shadow(color: Color.accentColor.opacity(0.22), radius: 12, x: 0, y: 6)
    }

    // MARK: - Pending Update Row

    private func pendingUpdateRow(_ app: PortalApp) -> some View {
        let isExpanded = expandedSlugs.contains(app.slug)
        let installState = state.installState(for: app)
        let notes = app.currentRelease?.releaseNotes.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""

        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 12) {
                NavigationLink(value: app) {
                    HStack(spacing: 12) {
                        AppIconView(app: app, size: 56)

                        VStack(alignment: .leading, spacing: 4) {
                            Text(app.displayName)
                                .font(.headline)
                                .foregroundStyle(.primary)
                                .lineLimit(1)

                            if case .updateAvailable(let oldBuild, let newBuild) = installState,
                               let rel = app.currentRelease {
                                Text("v\(rel.version) · B\(oldBuild) → B\(newBuild) · \(StoreFormatting.byteSizeString(rel.ipaSizeBytes))")
                                    .font(.caption.weight(.medium))
                                    .foregroundStyle(.secondary)
                                    .lineLimit(1)
                            }

                            HStack(spacing: 6) {
                                Label("存档自动保留", systemImage: "checkmark.shield.fill")
                                    .font(.caption2.weight(.semibold))
                                    .foregroundStyle(.green)
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 2)
                                    .background(Color.green.opacity(0.12), in: Capsule())

                                if let createdAt = app.currentRelease?.createdAt, !createdAt.isEmpty {
                                    Text(StoreFormatting.relativeDateString(createdAt))
                                        .font(.caption2)
                                        .foregroundStyle(.tertiary)
                                }
                            }
                        }
                    }
                }
                .buttonStyle(.plain)

                Spacer(minLength: 6)

                InstallPillButton(
                    state: installState,
                    isLoading: state.installingSlug == app.slug,
                    style: .standard,
                    action: {
                        Task { await state.installApp(app) }
                    }
                )
            }

            if !notes.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text(notes)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .lineLimit(isExpanded ? nil : 2)
                        .fixedSize(horizontal: false, vertical: true)

                    if notes.count > 48 || notes.contains("\n") {
                        Button {
                            Haptics.lightTap()
                            if isExpanded {
                                expandedSlugs.remove(app.slug)
                            } else {
                                expandedSlugs.insert(app.slug)
                            }
                        } label: {
                            Text(isExpanded ? "收起更新说明" : "展开全部说明")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(Color.accentColor)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.top, 2)
            }
        }
        .swipeActions(edge: .trailing) {
            Button {
                state.markCurrentInstalled(app)
            } label: {
                Label("标记已装", systemImage: "checkmark.circle")
            }
            .tint(.green)
        }
    }

    // MARK: - Up-to-Date Row

    private func upToDateRow(_ app: PortalApp) -> some View {
        let isStoreSelf = app.bundleId.lowercased() == state.storeBundleId.lowercased()
        let record = state.installedRecords[app.slug]

        return HStack(spacing: 12) {
            NavigationLink(value: app) {
                HStack(spacing: 12) {
                    AppIconView(app: app, size: 50)

                    VStack(alignment: .leading, spacing: 3) {
                        Text(app.displayName)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(.primary)
                            .lineLimit(1)

                        if isStoreSelf {
                            Text("当前运行 Build \(state.storeBuildNumber) · 已是最新")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        } else if let record {
                            Text("已装 v\(record.version) (B\(record.buildNumber)) · \(StoreFormatting.relativeDateString(record.installedAt))")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                    }
                }
            }
            .buttonStyle(.plain)

            Spacer(minLength: 6)

            InstallPillButton(
                state: state.installState(for: app),
                isLoading: state.installingSlug == app.slug,
                style: .standard,
                action: {
                    Task { await state.installApp(app) }
                }
            )
        }
        .swipeActions(edge: .trailing) {
            if !isStoreSelf {
                Button(role: .destructive) {
                    state.clearInstalledRecord(app)
                } label: {
                    Label("清除记录", systemImage: "trash")
                }
            }
        }
    }

    // MARK: - Untracked Row (1-Tap Sync for Xcode-Installed Apps)

    private func untrackedRow(_ app: PortalApp) -> some View {
        HStack(spacing: 12) {
            NavigationLink(value: app) {
                HStack(spacing: 12) {
                    AppIconView(app: app, size: 46)

                    VStack(alignment: .leading, spacing: 2) {
                        Text(app.displayName)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(.primary)
                            .lineLimit(1)

                        if let rel = app.currentRelease {
                            Text("线上 v\(rel.version) · B\(rel.buildNumber) · \(StoreFormatting.byteSizeString(rel.ipaSizeBytes))")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                    }
                }
            }
            .buttonStyle(.plain)

            Spacer(minLength: 6)

            Button {
                state.markCurrentInstalled(app)
            } label: {
                Text("标记已装")
                    .font(.caption.weight(.bold))
                    .foregroundStyle(Color.accentColor)
                    .padding(.horizontal, 11)
                    .padding(.vertical, 6)
                    .background(Color.accentColor.opacity(0.12), in: Capsule())
            }
            .buttonStyle(.plain)
        }
    }

    private var allUpToDateBanner: some View {
        HStack(spacing: 14) {
            Image(systemName: "checkmark.seal.fill")
                .font(.system(size: 30))
                .foregroundStyle(.green)

            VStack(alignment: .leading, spacing: 3) {
                Text("已跟踪应用全部为最新版")
                    .font(.subheadline.weight(.semibold))
                Text("当前已同步 \(state.upToDateApps.count) 款应用，有新版本时这里会第一时间亮起角标。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
        }
        .padding(16)
        .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 18, style: .continuous))
    }
}
