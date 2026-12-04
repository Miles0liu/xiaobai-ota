import StoreCore
import SwiftUI
import UIKit

/// Tab 1: 「商店」 — Apple App Store-grade discovery & 20–30+ app catalog browser.
public struct DiscoverView: View {
    @Bindable var state: StoreAppState
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private let gridColumns = [
        GridItem(.flexible(), spacing: 12),
        GridItem(.flexible(), spacing: 12),
    ]

    public init(state: StoreAppState) {
        self.state = state
    }

    public var body: some View {
        NavigationStack {
            Group {
                if state.layoutMode == .list {
                    listLayoutContent
                } else {
                    gridLayoutContent
                }
            }
            .background(Color(.systemGroupedBackground))
            .navigationTitle("小白商店")
            .navigationBarTitleDisplayMode(.large)
            .searchable(
                text: $state.searchText,
                placement: .navigationBarDrawer(displayMode: .automatic),
                prompt: "搜索应用、分类或更新说明"
            )
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    ChannelHealthPill(
                        activeChannel: state.activeChannel,
                        latencyMs: state.activeChannelLatencyMs,
                        isProbing: state.isProbingChannels,
                        onTap: {
                            Task { await state.reprobeChannels(showToast: true) }
                        }
                    )
                }

                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button {
                        Haptics.selection()
                        withAnimation(reduceMotion ? nil : .spring(response: 0.28, dampingFraction: 0.85)) {
                            state.layoutMode = (state.layoutMode == .list) ? .grid : .list
                        }
                    } label: {
                        Image(systemName: state.layoutMode == .list ? "square.grid.2x2" : "list.bullet.rectangle.portrait")
                    }
                    .accessibilityLabel(state.layoutMode == .list ? "切换为双列宫格视图" : "切换为精致列表视图")

                    Menu {
                        ForEach(CatalogSortMode.allCases) { mode in
                            Button {
                                Haptics.selection()
                                state.sortMode = mode
                            } label: {
                                Label(mode.displayTitle, systemImage: state.sortMode == mode ? "checkmark" : mode.symbolName)
                            }
                        }
                    } label: {
                        Image(systemName: "arrow.up.arrow.down")
                    }
                    .accessibilityLabel("排序方式：\(state.sortMode.displayTitle)")
                }
            }
            .navigationDestination(for: PortalApp.self) { app in
                AppDetailView(app: app, state: state)
            }
        }
    }

    // MARK: - List Mode (Native Swipe-to-Pin + Smooth 120Hz List)

    private var listLayoutContent: some View {
        List {
            // Top Editorial Hero + Filter Chips
            Section {
                headerStack
                    .listRowInsets(EdgeInsets(top: 6, leading: 0, bottom: 8, trailing: 0))
                    .listRowBackground(Color.clear)
                    .listRowSeparator(.hidden)
            }

            // Catalog Section
            let displayed = state.displayedApps
            if state.isLoadingApps && state.apps.isEmpty {
                Section {
                    loadingStateView
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                }
            } else if displayed.isEmpty {
                Section {
                    emptyStateView
                        .listRowBackground(Color.clear)
                        .listRowSeparator(.hidden)
                }
            } else {
                Section {
                    ForEach(displayed) { app in
                        ZStack {
                            NavigationLink(value: app) {
                                EmptyView()
                            }
                            .opacity(0)

                            AppListRow(
                                app: app,
                                installState: state.installState(for: app),
                                isPinned: state.isPinned(app.slug),
                                showAudienceBadge: state.currentRole.isOwner,
                                isInstalling: state.installingSlug == app.slug,
                                onInstallTap: {
                                    Task { await state.installApp(app) }
                                }
                            )
                        }
                        .listRowInsets(EdgeInsets(top: 4, leading: 16, bottom: 4, trailing: 16))
                        .listRowBackground(Color(.secondarySystemGroupedBackground))
                        .swipeActions(edge: .leading, allowsFullSwipe: true) {
                            Button {
                                state.togglePin(app)
                            } label: {
                                Label(
                                    state.isPinned(app.slug) ? "取消置顶" : "置顶",
                                    systemImage: state.isPinned(app.slug) ? "pin.slash.fill" : "pin.fill"
                                )
                            }
                            .tint(.orange)
                        }
                        .contextMenu {
                            appContextMenu(for: app)
                        }
                    }
                } header: {
                    catalogSectionHeader(count: displayed.count)
                }
            }
        }
        .listStyle(.insetGrouped)
        .scrollContentBackground(.hidden)
        .refreshable {
            await state.refreshApps(silent: false)
        }
    }

    // MARK: - 2-Column Grid Mode (Compact 20–30 Apps Overview)

    private var gridLayoutContent: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 16) {
                headerStack
                    .padding(.top, 6)

                let displayed = state.displayedApps
                if state.isLoadingApps && state.apps.isEmpty {
                    loadingStateView
                        .padding(.horizontal, 16)
                } else if displayed.isEmpty {
                    emptyStateView
                        .padding(.horizontal, 16)
                } else {
                    catalogSectionHeader(count: displayed.count)
                        .padding(.horizontal, 20)

                    LazyVGrid(columns: gridColumns, spacing: 12) {
                        ForEach(displayed) { app in
                            NavigationLink(value: app) {
                                AppGridCard(
                                    app: app,
                                    installState: state.installState(for: app),
                                    isPinned: state.isPinned(app.slug),
                                    showAudienceBadge: state.currentRole.isOwner,
                                    isInstalling: state.installingSlug == app.slug,
                                    onPinTap: {
                                        state.togglePin(app)
                                    },
                                    onInstallTap: {
                                        Task { await state.installApp(app) }
                                    }
                                )
                            }
                            .buttonStyle(.plain)
                            .contextMenu {
                                appContextMenu(for: app)
                            }
                        }
                    }
                    .padding(.horizontal, 16)
                }
            }
            .padding(.bottom, 24)
        }
        .refreshable {
            await state.refreshApps(silent: false)
        }
    }

    // MARK: - Shared Header (Error Banner, Featured Spotlight, Category Chips)

    private var headerStack: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let catalogError = state.catalogError, !catalogError.isEmpty {
                HStack(spacing: 10) {
                    Image(systemName: "wifi.exclamationmark")
                        .foregroundStyle(.orange)
                    Text(catalogError)
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(.primary)
                    Spacer()
                    Button("重试") {
                        Task { await state.refreshApps(silent: false) }
                    }
                    .font(.footnote.bold())
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .padding(.horizontal, 16)
            }

            // Editorial Featured Spotlight Card (visible when browsing "全部" without active search)
            if let featured = state.featuredApp {
                NavigationLink(value: featured) {
                    FeaturedSpotlightCard(
                        app: featured,
                        installState: state.installState(for: featured),
                        isPinned: state.isPinned(featured.slug),
                        isInstalling: state.installingSlug == featured.slug,
                        onInstallTap: {
                            Task { await state.installApp(featured) }
                        }
                    )
                }
                .buttonStyle(.plain)
                .padding(.horizontal, 16)
            }

            // Horizontal Category Filter Chips with Live Counts
            if !state.apps.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(state.filterChips) { chip in
                            filterChipButton(chip)
                        }
                    }
                    .padding(.horizontal, 16)
                }
                .scrollClipDisabled()
            }
        }
    }

    private func filterChipButton(_ chip: FilterChipItem) -> some View {
        let isSelected = state.selectedFilter == chip.filter
        return Button {
            Haptics.selection()
            withAnimation(reduceMotion ? nil : .spring(response: 0.28, dampingFraction: 0.85)) {
                state.selectedFilter = chip.filter
            }
        } label: {
            HStack(spacing: 5) {
                if let symbol = chip.filter.symbolName {
                    Image(systemName: symbol)
                        .font(.caption2.weight(.semibold))
                }
                Text(chip.filter.displayTitle)
                    .font(.subheadline.weight(isSelected ? .semibold : .medium))
                Text("\(chip.count)")
                    .font(.caption2.weight(.bold))
                    .padding(.horizontal, 5)
                    .padding(.vertical, 1)
                    .background(
                        isSelected ? Color.white.opacity(0.24) : Color.primary.opacity(0.08),
                        in: Capsule()
                    )
            }
            .foregroundStyle(isSelected ? .white : .primary)
            .padding(.horizontal, 13)
            .padding(.vertical, 8)
            .background(
                isSelected ? Color.accentColor : Color(.secondarySystemGroupedBackground),
                in: Capsule()
            )
            .overlay(
                Capsule()
                    .strokeBorder(
                        isSelected ? Color.clear : Color.primary.opacity(0.08),
                        lineWidth: 0.75
                    )
            )
            .shadow(
                color: isSelected ? Color.accentColor.opacity(0.24) : .clear,
                radius: 8,
                x: 0,
                y: 4
            )
        }
        .buttonStyle(.plain)
    }

    private func catalogSectionHeader(count: Int) -> some View {
        HStack {
            Text(sectionTitle(count: count))
                .font(.footnote.weight(.semibold))
                .foregroundStyle(.secondary)
                .textCase(nil)

            Spacer()

            let updateCount = state.pendingUpdateApps.count
            if updateCount > 0 && state.selectedFilter == .all && state.searchText.isEmpty {
                Text("\(updateCount) 款待更新")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.accentColor)
                    .textCase(nil)
            }
        }
    }

    private func sectionTitle(count: Int) -> String {
        if !state.searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "搜索结果 · 共 \(count) 款"
        }
        return "\(state.selectedFilter.displayTitle)应用 · \(count) 款"
    }

    @ViewBuilder
    private func appContextMenu(for app: PortalApp) -> some View {
        Button {
            state.togglePin(app)
        } label: {
            Label(
                state.isPinned(app.slug) ? "取消置顶" : "置顶到顶部",
                systemImage: state.isPinned(app.slug) ? "pin.slash" : "pin"
            )
        }

        if app.currentRelease != nil {
            Button {
                state.markCurrentInstalled(app)
            } label: {
                Label("标记当前版已安装", systemImage: "checkmark.circle")
            }
        }

        Button {
            UIPasteboard.general.string = app.bundleId
            Haptics.lightTap()
            state.showToast("已复制 Bundle ID", style: .info)
        } label: {
            Label("复制 Bundle ID", systemImage: "doc.on.doc")
        }
    }

    private var loadingStateView: some View {
        VStack(spacing: 14) {
            ProgressView()
                .controlSize(.large)
            Text("正在同步家庭应用目录…")
                .font(.subheadline)
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 56)
    }

    @ViewBuilder
    private var emptyStateView: some View {
        if !state.searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            ContentUnavailableView.search(text: state.searchText)
                .padding(.vertical, 32)
        } else if state.selectedFilter != .all {
            ContentUnavailableView {
                Label("该分类暂无应用", systemImage: "square.grid.2x2")
            } description: {
                Text("切换到「全部」即可浏览家庭应用中心的所有应用。")
            } actions: {
                Button("查看全部应用") {
                    state.selectedFilter = .all
                }
                .buttonStyle(.borderedProminent)
            }
            .padding(.vertical, 32)
        } else {
            ContentUnavailableView {
                Label("暂无可安装应用", systemImage: "bag")
            } description: {
                Text("下拉刷新以重新同步最新家庭应用列表。")
            } actions: {
                Button("立即刷新") {
                    Task { await state.refreshApps(silent: false) }
                }
                .buttonStyle(.borderedProminent)
            }
            .padding(.vertical, 32)
        }
    }
}
