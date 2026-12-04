import StoreCore
import SwiftUI

/// Tab 3: 「我的」 — Warm, calm & minimal for Family role; full Environment Health Dashboard,
/// channel strategy controls, QR sharing, and Keychain LAN admin token for Owner role.
public struct AccountOpsView: View {
    @Bindable var state: StoreAppState

    @State private var showQRShareSheet: Bool = false
    @State private var showAdminTokenSheet: Bool = false
    @State private var adminTokenDraft: String = ""
    @State private var showLogoutConfirm: Bool = false

    public init(state: StoreAppState) {
        self.state = state
    }

    public var body: some View {
        NavigationStack {
            List {
                memberProfileSection
                networkChannelSection

                if state.currentRole.isOwner {
                    ownerHealthDashboardSection
                    ownerOperationsSection
                }

                storeMaintenanceSection
                signOutSection
            }
            .listStyle(.insetGrouped)
            .navigationTitle("我的")
            .navigationBarTitleDisplayMode(.large)
            .refreshable {
                await state.reprobeChannels(showToast: false)
                await state.refreshApps(silent: true)
                await state.refreshIconCacheSize()
            }
            .task {
                await state.refreshIconCacheSize()
            }
            .sheet(isPresented: $showQRShareSheet) {
                QRShareSheet()
            }
            .sheet(isPresented: $showAdminTokenSheet) {
                adminTokenConfigSheet
            }
            .alert("确认退出登录？", isPresented: $showLogoutConfirm) {
                Button("退出登录", role: .destructive) {
                    Task { await state.logout() }
                }
                Button("取消", role: .cancel) {}
            } message: {
                Text("退出后将清除本机登录会话，下次需要重新输入访问码或扫描邀请二维码。")
            }
        }
    }

    // MARK: - 1. Member Header Card

    private var memberProfileSection: some View {
        Section {
            HStack(spacing: 16) {
                ZStack {
                    Circle()
                        .fill(
                            LinearGradient(
                                colors: state.currentRole.isOwner
                                    ? [Color(red: 0.16, green: 0.48, blue: 0.98), Color(red: 0.44, green: 0.28, blue: 0.92)]
                                    : [Color(red: 0.98, green: 0.48, blue: 0.56), Color(red: 0.96, green: 0.64, blue: 0.36)],
                                startPoint: .topLeading,
                                endPoint: .bottomTrailing
                            )
                        )
                        .frame(width: 58, height: 58)

                    Image(systemName: state.currentRole.isOwner ? "crown.fill" : "heart.fill")
                        .font(.title2.weight(.semibold))
                        .foregroundStyle(.white)
                }

                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 8) {
                        Text(state.currentMemberName)
                            .font(.title3.bold())
                        Text(state.currentRole.displayTitle)
                            .font(.caption2.weight(.bold))
                            .foregroundStyle(state.currentRole.isOwner ? Color.accentColor : .pink)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(
                                (state.currentRole.isOwner ? Color.accentColor : Color.pink).opacity(0.13),
                                in: Capsule()
                            )
                    }

                    Text(
                        state.currentRole.isOwner
                            ? "全量应用可见 · 支持证书巡检与内网回滚"
                            : "家庭安全直连 · 免 VPN 随时获取与更新应用"
                    )
                    .font(.caption)
                    .foregroundStyle(.secondary)
                }

                Spacer(minLength: 0)
            }
            .padding(.vertical, 6)
        }
    }

    // MARK: - 2. Network & Smart Multi-Channel Section

    private var networkChannelSection: some View {
        Section {
            HStack {
                Label("当前优选通道", systemImage: state.activeChannel?.symbolName ?? "network")
                Spacer()
                if state.isProbingChannels {
                    ProgressView()
                        .controlSize(.small)
                } else if let active = state.activeChannel {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(StoreTheme.channelColor(active))
                            .frame(width: 8, height: 8)
                        Text(active.displayName)
                            .font(.subheadline.weight(.semibold))
                        if let ms = state.activeChannelLatencyMs {
                            Text("\(ms)ms")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                    }
                } else {
                    Text("等待测速")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }
            }

            if state.currentRole.isOwner {
                Picker("通道优选策略", selection: Binding(
                    get: { state.channelPolicy },
                    set: { newPolicy in
                        Task { await state.updateChannelPolicy(newPolicy) }
                    }
                )) {
                    ForEach(ChannelPolicy.allCases) { policy in
                        Text(policy.displayTitle).tag(policy)
                    }
                }

                // Live 4-channel latency breakdown
                ForEach(OTAChannel.allCases) { channel in
                    let probe = state.probeResults[channel]
                    let isSelected = state.activeChannel == channel
                    HStack(spacing: 10) {
                        Circle()
                            .fill(probe?.reachable == true ? StoreTheme.channelColor(channel) : Color.secondary.opacity(0.32))
                            .frame(width: 8, height: 8)

                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                Text(channel.displayName)
                                    .font(.subheadline.weight(isSelected ? .semibold : .regular))
                                if isSelected {
                                    Text("使用中")
                                        .font(.caption2.weight(.bold))
                                        .foregroundStyle(Color.accentColor)
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 1)
                                        .background(Color.accentColor.opacity(0.12), in: Capsule())
                                }
                            }
                            Text(channel.subtitle)
                                .font(.caption2)
                                .foregroundStyle(.tertiary)
                        }

                        Spacer()

                        if let probe {
                            if probe.reachable, let ms = probe.latencyMs {
                                Text("\(ms) ms")
                                    .font(.caption.monospacedDigit().weight(.medium))
                                    .foregroundStyle(.secondary)
                            } else {
                                Text("不可达")
                                    .font(.caption)
                                    .foregroundStyle(.tertiary)
                            }
                        } else {
                            Text("未探测")
                                .font(.caption)
                                .foregroundStyle(.tertiary)
                        }
                    }
                }
            }

            Button {
                Task { await state.reprobeChannels(showToast: true) }
            } label: {
                Label(state.isProbingChannels ? "正在测速优选…" : "重新测速优选通道", systemImage: "bolt.horizontal.circle")
            }
            .disabled(state.isProbingChannels)
        } header: {
            Text("网络连接")
        } footer: {
            if state.currentRole.isOwner {
                Text(state.channelPolicy.detailDescription)
            } else {
                Text("小白商店会自动选择家庭内网、5G 直连或外网通用通道，无需手动切换或开启 VPN。")
            }
        }
    }

    // MARK: - 3. Owner Environment Health Dashboard

    private var ownerHealthDashboardSection: some View {
        Section {
            if let summary = state.healthSummary {
                let report = summary.normalized()

                // Overall Health Banner Row
                HStack(spacing: 12) {
                    Circle()
                        .fill(StoreTheme.severityColor(report.overallSeverity))
                        .frame(width: 11, height: 11)

                    VStack(alignment: .leading, spacing: 3) {
                        Text(report.overallSeverity == .ok ? "全部环境健康正常" : "发现需关注的证书或通道项")
                            .font(.subheadline.weight(.semibold))
                        if !report.summaryText.isEmpty {
                            Text(report.summaryText)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }

                    Spacer()

                    Text(report.overallSeverity.displayTitle)
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(StoreTheme.severityColor(report.overallSeverity))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(StoreTheme.severityColor(report.overallSeverity).opacity(0.14), in: Capsule())
                }
                .padding(.vertical, 2)

                // Individual Health Metric Rows
                ForEach(report.rows) { row in
                    HStack(alignment: .center, spacing: 10) {
                        Circle()
                            .fill(StoreTheme.severityColor(row.severity))
                            .frame(width: 8, height: 8)

                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 6) {
                                Text(row.group)
                                    .font(.caption2.weight(.semibold))
                                    .foregroundStyle(.secondary)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 1)
                                    .background(Color(.tertiarySystemGroupedBackground), in: Capsule())
                                Text(row.title)
                                    .font(.subheadline.weight(.medium))
                                    .lineLimit(1)
                            }
                            if !row.subtitle.isEmpty {
                                Text(row.subtitle)
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                                    .lineLimit(2)
                            }
                        }

                        Spacer(minLength: 6)

                        Text(row.badgeText)
                            .font(.caption2.weight(.bold).monospacedDigit())
                            .foregroundStyle(StoreTheme.severityColor(row.severity))
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(StoreTheme.severityColor(row.severity).opacity(0.13), in: Capsule())
                    }
                }

                if !report.updatedAt.isEmpty {
                    HStack {
                        Text("最近巡检上报")
                            .font(.caption)
                            .foregroundStyle(.tertiary)
                        Spacer()
                        Text(StoreFormatting.fullDateTimeString(report.updatedAt))
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.tertiary)
                    }
                }
            } else {
                HStack(spacing: 10) {
                    Image(systemName: "checkmark.shield")
                        .foregroundStyle(.secondary)
                    Text("暂未收到 Mac Watchdog 上报的证书与通道健康快照。")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
                .padding(.vertical, 4)
            }
        } header: {
            Text("环境健康仪表盘")
        }
    }

    // MARK: - 4. Owner Ops Tools (QR Share + Keychain Admin Token)

    private var ownerOperationsSection: some View {
        Section {
            Button {
                Haptics.lightTap()
                showQRShareSheet = true
            } label: {
                Label("分享家庭门户二维码", systemImage: "qrcode")
            }

            Button {
                Haptics.lightTap()
                adminTokenDraft = ""
                showAdminTokenSheet = true
            } label: {
                HStack {
                    Label("内网管理员令牌", systemImage: "key.viewfinder")
                    Spacer()
                    Text(state.hasOwnerAdminToken ? "已保存至钥匙串" : "未配置")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(state.hasOwnerAdminToken ? .green : .secondary)
                }
            }
        } header: {
            Text("主人管理")
        } footer: {
            Text("管理员令牌仅加密存于本机 iOS 钥匙串，用于在内网或 Tailscale 下执行历史版本回滚。")
        }
    }

    // MARK: - 5. Store Self-Update & Cache Maintenance

    private var storeMaintenanceSection: some View {
        Section {
            HStack {
                Label("小白商店版本", systemImage: "bag.fill")
                Spacer()
                Text("v\(state.storeVersion) · Build \(state.storeBuildNumber)")
                    .font(.subheadline.monospacedDigit())
                    .foregroundStyle(.secondary)
            }

            Button {
                Task { await state.checkSelfUpdate(force: true) }
            } label: {
                HStack {
                    Label("检查商店自身更新", systemImage: "arrow.triangle.2.circlepath")
                    Spacer()
                    if state.isCheckingSelfUpdate {
                        ProgressView()
                            .controlSize(.small)
                    } else if let update = state.selfUpdateAvailable {
                        Text("发现 B\(update.latestBuild)")
                            .font(.caption.weight(.bold))
                            .foregroundStyle(Color.accentColor)
                    }
                }
            }
            .disabled(state.isCheckingSelfUpdate)

            Button {
                Task { await state.clearIconCache() }
            } label: {
                HStack {
                    Label("清理应用图标缓存", systemImage: "trash")
                    Spacer()
                    Text(state.iconCacheBytes > 0 ? StoreFormatting.byteSizeString(state.iconCacheBytes) : "0 KB")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
            }
        } header: {
            Text("关于与存储")
        }
    }

    // MARK: - 6. Sign Out

    private var signOutSection: some View {
        Section {
            Button(role: .destructive) {
                Haptics.warning()
                showLogoutConfirm = true
            } label: {
                HStack {
                    Spacer()
                    Text("退出登录")
                        .fontWeight(.semibold)
                    Spacer()
                }
            }
        }
    }

    // MARK: - Keychain Admin Token Config Sheet

    private var adminTokenConfigSheet: some View {
        NavigationStack {
            Form {
                Section {
                    SecureField("输入 OTA_ADMIN_TOKEN", text: $adminTokenDraft)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                } header: {
                    Text("内网管理员 Bearer 令牌")
                } footer: {
                    Text("令牌通过 kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly 加密存储于本机钥匙串，绝不写入 UserDefaults 或日志。仅在连接家庭内网 / Tailscale 时允许回滚线上版本。")
                }

                Section {
                    Button {
                        state.saveOwnerAdminToken(adminTokenDraft)
                        adminTokenDraft = ""
                        showAdminTokenSheet = false
                    } label: {
                        Text("保存至钥匙串")
                            .fontWeight(.semibold)
                            .frame(maxWidth: .infinity)
                    }
                    .disabled(adminTokenDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    if state.hasOwnerAdminToken {
                        Button(role: .destructive) {
                            state.clearOwnerAdminToken()
                            adminTokenDraft = ""
                            showAdminTokenSheet = false
                        } label: {
                            Text("清除已保存的令牌")
                                .frame(maxWidth: .infinity)
                        }
                    }
                }
            }
            .navigationTitle("内网管理员令牌")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") {
                        adminTokenDraft = ""
                        showAdminTokenSheet = false
                    }
                }
            }
        }
        .presentationDetents([.medium])
        .presentationDragIndicator(.visible)
    }
}
