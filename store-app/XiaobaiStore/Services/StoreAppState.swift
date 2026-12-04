import FamilyOTAUpdater
import Foundation
import Observation
import StoreCore
import SwiftUI
import UIKit

// MARK: - Supporting UI State Types

public enum AuthState: Equatable {
    case restoring
    case unauthenticated
    case authenticated(AuthSessionInfo)

    public var sessionInfo: AuthSessionInfo? {
        if case .authenticated(let info) = self { return info }
        return nil
    }
}

public struct InstallGuideContext: Identifiable, Equatable {
    public let id = UUID()
    public let appName: String
    public let version: String
    public let buildNumber: Int
    public let installURL: URL
    public let channelName: String
    public let isUpdate: Bool
}

public struct ToastMessage: Identifiable, Equatable {
    public enum Style: Equatable {
        case info
        case success
        case warning
        case error
    }

    public let id = UUID()
    public let text: String
    public let style: Style
}

// MARK: - Central App State (@Observable)

@MainActor
@Observable
public final class StoreAppState {
    // Auth & Session
    public private(set) var authState: AuthState = .restoring
    public private(set) var authErrorMessage: String?
    public private(set) var isAuthenticating: Bool = false

    // Multi-Channel Networking
    public private(set) var channelPolicy: ChannelPolicy
    public private(set) var activeChannel: OTAChannel?
    public private(set) var probeResults: [OTAChannel: ChannelProbeResult] = [:]
    public private(set) var isProbingChannels: Bool = false

    // Catalog & Browsing (20-30+ Apps Scale)
    public private(set) var apps: [PortalApp] = []
    public private(set) var healthSummary: HealthSummary?
    public private(set) var isLoadingApps: Bool = false
    public private(set) var catalogError: String?
    public private(set) var lastRefreshedAt: Date?

    public var searchText: String = ""
    public var selectedFilter: CatalogFilter = .all
    public var layoutMode: CatalogLayoutMode {
        didSet {
            UserDefaults.standard.set(layoutMode.rawValue, forKey: Self.layoutModeKey)
        }
    }
    public var sortMode: CatalogSortMode {
        didSet {
            UserDefaults.standard.set(sortMode.rawValue, forKey: Self.sortModeKey)
        }
    }

    // Pins & Local Install Tracking
    public private(set) var pinnedSlugs: Set<String> = []
    public private(set) var installedRecords: [String: InstalledAppRecord] = [:]

    // Historical Releases & Install Actions
    public private(set) var releasesBySlug: [String: [ReleaseHistoryItem]] = [:]
    public private(set) var loadingReleasesSlugs: Set<String> = []
    public private(set) var installingSlug: String?
    public private(set) var rollingBackReleaseId: String?

    // Global Sheets & Banners
    public var activeInstallGuide: InstallGuideContext?
    public var toast: ToastMessage?

    // Owner Admin Token presence (never expose raw secret in state!)
    public private(set) var hasOwnerAdminToken: Bool = false

    // Icon Cache Metrics
    public private(set) var iconCacheBytes: Int64 = 0

    // Self-Updater (`FamilyOTAUpdater` SDK)
    public let selfUpdater: FamilyOTAUpdater
    public private(set) var selfUpdateAvailable: OTAUpdateInfo?
    public private(set) var isCheckingSelfUpdate: Bool = false

    // Store Bundle Metadata
    public let storeBundleId: String
    public let storeVersion: String
    public let storeBuildNumber: Int

    // Dependencies
    private let credentials: SessionCredentialManager
    private let pinStore: PinStore
    private let installTracker: InstallTracker
    private let apiClient: StoreAPIClient
    private var toastDismissTask: Task<Void, Never>?

    private static let layoutModeKey = "com.example.ota.store.layoutMode"
    private static let sortModeKey = "com.example.ota.store.sortMode"
    private static let channelPolicyKey = "com.example.ota.store.channelPolicy"

    public init(
        keychain: KeychainStore = KeychainStore(),
        pinStore: PinStore = PinStore(),
        installTracker: InstallTracker = InstallTracker()
    ) {
        self.credentials = SessionCredentialManager(store: keychain)
        self.pinStore = pinStore
        self.installTracker = installTracker

        let savedPolicy = UserDefaults.standard.string(forKey: Self.channelPolicyKey)
            .flatMap(ChannelPolicy.init(rawValue:)) ?? .auto
        self.channelPolicy = savedPolicy
        self.apiClient = StoreAPIClient(policy: savedPolicy)

        self.layoutMode = UserDefaults.standard.string(forKey: Self.layoutModeKey)
            .flatMap(CatalogLayoutMode.init(rawValue:)) ?? .list
        self.sortMode = UserDefaults.standard.string(forKey: Self.sortModeKey)
            .flatMap(CatalogSortMode.init(rawValue:)) ?? .pinnedRecent

        self.pinnedSlugs = pinStore.pinnedSlugs
        self.installedRecords = installTracker.allRecords()
        self.hasOwnerAdminToken = self.credentials.hasOwnerAdminToken()

        let info = Bundle.main.infoDictionary ?? [:]
        self.storeBundleId = Bundle.main.bundleIdentifier ?? "com.example.ota.store"
        self.storeVersion = (info["CFBundleShortVersionString"] as? String) ?? "1.0.0"
        if let buildStr = info["CFBundleVersion"] as? String, let parsed = Int(buildStr) {
            self.storeBuildNumber = parsed
        } else {
            self.storeBuildNumber = 1
        }

        // Configure `FamilyOTAUpdater` for Store self-updates using build-time injected `OTAClientToken`
        let slug = (info["OTAAppSlug"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "store"
        let clientToken = (info["OTAClientToken"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let rawEndpoints = (info["OTAEndpoints"] as? [String]) ?? [
            OTAChannel.ipv6.originString,
            OTAChannel.frp.originString,
        ]
        let endpoints = rawEndpoints.compactMap { URL(string: $0) }
        let updaterConfig = OTAUpdateConfiguration(
            appSlug: slug,
            clientToken: clientToken,
            endpoints: endpoints.isEmpty ? [OTAChannel.ipv6.baseURL, OTAChannel.frp.baseURL] : endpoints,
            channel: "stable",
            minimumCheckInterval: 1800,
            requestTimeout: 6.0
        )
        self.selfUpdater = FamilyOTAUpdater(config: updaterConfig)
    }

    // MARK: - Computed Properties

    public var currentRole: UserRole {
        authState.sessionInfo?.role ?? .family
    }

    public var currentMemberName: String {
        authState.sessionInfo?.effectiveDisplayName ?? "家人"
    }

    public var activeChannelLatencyMs: Int? {
        guard let activeChannel else { return nil }
        return probeResults[activeChannel]?.latencyMs
    }

    public var filterChips: [FilterChipItem] {
        CatalogEngine.buildFilterChips(
            apps: apps,
            pinnedSlugs: pinnedSlugs,
            role: currentRole,
            installStateProvider: { [self] app in installState(for: app) }
        )
    }

    public var displayedApps: [PortalApp] {
        CatalogEngine.filterAndSort(
            apps: apps,
            query: searchText,
            filter: selectedFilter,
            sort: sortMode,
            pinnedSlugs: pinnedSlugs,
            installStateProvider: { [self] app in installState(for: app) }
        )
    }

    public var featuredApp: PortalApp? {
        guard searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              selectedFilter == .all else {
            return nil
        }
        return CatalogEngine.pickFeaturedApp(from: apps)
    }

    public var pendingUpdateApps: [PortalApp] {
        apps
            .filter { installState(for: $0).isUpdateAvailable }
            .sorted {
                ($0.currentRelease?.createdDate ?? .distantPast) > ($1.currentRelease?.createdDate ?? .distantPast)
            }
    }

    public var upToDateApps: [PortalApp] {
        apps
            .filter {
                if case .upToDate = installState(for: $0) { return true }
                return false
            }
            .sorted {
                let d0 = installedRecords[$0.slug]?.installedAt ?? .distantPast
                let d1 = installedRecords[$1.slug]?.installedAt ?? .distantPast
                return d0 > d1
            }
    }

    public var untrackedApps: [PortalApp] {
        apps
            .filter {
                if case .notInstalled = installState(for: $0) { return true }
                return false
            }
            .sorted { $0.displayName.localizedStandardCompare($1.displayName) == .orderedAscending }
    }

    public var pendingUpdatesBadgeCount: Int {
        CatalogEngine.pendingUpdatesCount(
            apps: apps,
            trackedBuilds: installedRecords.mapValues(\.buildNumber),
            selfBundleId: storeBundleId,
            selfBuildNumber: storeBuildNumber,
            hasExternalSelfUpdate: selfUpdateAvailable != nil
        )
    }

    public func installState(for app: PortalApp) -> AppInstallState {
        CatalogEngine.installState(
            for: app,
            trackedBuild: installedRecords[app.slug]?.buildNumber,
            selfBundleId: storeBundleId,
            selfBuildNumber: storeBuildNumber
        )
    }

    public func isPinned(_ slug: String) -> Bool {
        pinnedSlugs.contains(slug)
    }

    // MARK: - Lifecycle & Bootstrap

    public func bootstrap() async {
        async let cacheSizeTask: Void = refreshIconCacheSize()
        async let probeTask: Void = reprobeChannels(showToast: false)

        guard let storedToken = credentials.readSessionToken(), !storedToken.isEmpty else {
            await probeTask
            await cacheSizeTask
            authState = .unauthenticated
            return
        }

        // Wait for fastest channel probe first so /auth/me & /portal/apps hit LAN/IPv6 immediately!
        await probeTask
        await cacheSizeTask

        do {
            let appsEnvelope = try await apiClient.fetchPortalApps(sessionToken: storedToken)
            syncChannelState(from: appsEnvelope.channel, latencyMs: appsEnvelope.latencyMs)
            enforceRoleAdminTokenPolicy(for: appsEnvelope.value.role)
            applyPortalPayload(appsEnvelope.value)
            let sessionInfo = AuthSessionInfo(
                authenticated: true,
                role: appsEnvelope.value.role,
                memberName: appsEnvelope.value.memberName,
                origin: appsEnvelope.value.origin
            )
            authState = .authenticated(sessionInfo)
            await checkSelfUpdate(force: false)
        } catch let err as StoreAPIError {
            if case .unauthorized = err {
                wipeSessionToLoginGate(message: "登录状态已过期，请重新验证")
            } else {
                // Offline or transient network error with existing Keychain token: try /auth/me or show login with gentle hint
                do {
                    let me = try await apiClient.fetchMe(sessionToken: storedToken)
                    syncChannelState(from: me.channel, latencyMs: me.latencyMs)
                    enforceRoleAdminTokenPolicy(for: me.value.role)
                    authState = .authenticated(me.value)
                    catalogError = err.localizedChineseMessage
                } catch let meErr as StoreAPIError {
                    if case .unauthorized = meErr {
                        wipeSessionToLoginGate(message: "登录状态已过期，请重新验证")
                    } else {
                        authState = .unauthenticated
                        authErrorMessage = meErr.localizedChineseMessage
                    }
                } catch {
                    authState = .unauthenticated
                    authErrorMessage = "网络暂不可达，请稍后重试"
                }
            }
        } catch {
            authState = .unauthenticated
            authErrorMessage = "网络连接异常，请稍后重试"
        }
    }

    // MARK: - Authentication

    public func loginWithPIN(_ rawPIN: String) async {
        let pin = rawPIN.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !pin.isEmpty else {
            authErrorMessage = "请输入家庭访问码"
            Haptics.warning()
            return
        }

        authErrorMessage = nil
        isAuthenticating = true
        defer { isAuthenticating = false }

        do {
            let result = try await apiClient.loginWithPIN(pin)
            clearInMemoryCatalogState()
            credentials.applyLogin(sessionToken: result.sessionToken, role: result.sessionInfo.role)
            hasOwnerAdminToken = credentials.hasOwnerAdminToken()
            activeChannel = result.channel
            await syncProbeSnapshot()
            authState = .authenticated(result.sessionInfo)
            Haptics.success()
            await refreshApps(silent: false)
            await checkSelfUpdate(force: false)
        } catch let err as StoreAPIError {
            authErrorMessage = err.localizedChineseMessage
            Haptics.error()
        } catch {
            authErrorMessage = "网络连接异常，请稍后重试"
            Haptics.error()
        }
    }

    @discardableResult
    public func loginWithMagicInput(_ rawInput: String) async -> Bool {
        guard let token = MagicTokenExtractor.extract(from: rawInput) else {
            authErrorMessage = "未识别到有效邀请码或邀请链接，请核对后重试"
            Haptics.warning()
            return false
        }

        authErrorMessage = nil
        isAuthenticating = true
        defer { isAuthenticating = false }

        do {
            let result = try await apiClient.loginWithMagicToken(token)
            clearInMemoryCatalogState()
            credentials.applyLogin(sessionToken: result.sessionToken, role: result.sessionInfo.role)
            hasOwnerAdminToken = credentials.hasOwnerAdminToken()
            activeChannel = result.channel
            await syncProbeSnapshot()
            authState = .authenticated(result.sessionInfo)
            Haptics.success()
            showToast("欢迎回来，\(result.sessionInfo.effectiveDisplayName)", style: .success)
            await refreshApps(silent: false)
            await checkSelfUpdate(force: false)
            return true
        } catch let err as StoreAPIError {
            authErrorMessage = err.localizedChineseMessage
            Haptics.error()
            return false
        } catch {
            authErrorMessage = "邀请登录失败，请检查网络连接"
            Haptics.error()
            return false
        }
    }

    public func handleDeepLink(_ url: URL) async {
        if let token = MagicTokenExtractor.extract(from: url.absoluteString) {
            clearInMemoryCatalogState()
            _ = await loginWithMagicInput(token)
        }
    }

    public func logout() async {
        if let token = credentials.readSessionToken() {
            await apiClient.logout(sessionToken: token)
        }
        Haptics.lightTap()
        wipeSessionToLoginGate(message: nil)
        showToast("已安全退出", style: .info)
    }

    private func clearInMemoryCatalogState() {
        apps = []
        healthSummary = nil
        releasesBySlug = [:]
        loadingReleasesSlugs = []
        rollingBackReleaseId = nil
        catalogError = nil
        activeInstallGuide = nil
        searchText = ""
        selectedFilter = .all
    }

    private func enforceRoleAdminTokenPolicy(for role: UserRole) {
        credentials.enforceRolePolicy(role)
        hasOwnerAdminToken = credentials.hasOwnerAdminToken()
    }

    private func wipeSessionToLoginGate(message: String?) {
        credentials.clearAllOnLogout()
        hasOwnerAdminToken = false
        selfUpdateAvailable = nil
        clearInMemoryCatalogState()
        authErrorMessage = message
        authState = .unauthenticated
    }

    // MARK: - Channel Management

    public func reprobeChannels(showToast shouldToast: Bool = true) async {
        guard !isProbingChannels else { return }
        isProbingChannels = true
        defer { isProbingChannels = false }

        let results = await apiClient.probeAllChannels()
        var map: [OTAChannel: ChannelProbeResult] = [:]
        for r in results { map[r.channel] = r }
        probeResults = map
        activeChannel = await apiClient.currentActiveChannel()

        if shouldToast {
            if let ch = activeChannel {
                let ms = probeResults[ch]?.latencyMs.map { " · \($0)ms" } ?? ""
                showToast("已优选通道：\(ch.displayName)\(ms)", style: .success)
                Haptics.lightTap()
            } else {
                showToast("暂未探测到可用通道，请检查网络", style: .warning)
                Haptics.warning()
            }
        }
    }

    public func updateChannelPolicy(_ newPolicy: ChannelPolicy) async {
        channelPolicy = newPolicy
        UserDefaults.standard.set(newPolicy.rawValue, forKey: Self.channelPolicyKey)
        await apiClient.setPolicy(newPolicy)
        activeChannel = await apiClient.currentActiveChannel()
        Haptics.selection()
        await reprobeChannels(showToast: true)
    }

    private func syncChannelState(from channel: OTAChannel, latencyMs: Int) {
        activeChannel = channel
        probeResults[channel] = ChannelProbeResult(channel: channel, reachable: true, latencyMs: latencyMs)
    }

    private func syncProbeSnapshot() async {
        probeResults = await apiClient.currentProbeResults()
        activeChannel = await apiClient.currentActiveChannel()
    }

    // MARK: - Catalog & Releases

    public func refreshApps(silent: Bool = false) async {
        guard let token = credentials.readSessionToken(), !token.isEmpty else {
            wipeSessionToLoginGate(message: "请先登录小白商店")
            return
        }
        if !silent {
            isLoadingApps = true
        }
        catalogError = nil
        defer { isLoadingApps = false }

        do {
            let envelope = try await apiClient.fetchPortalApps(sessionToken: token)
            syncChannelState(from: envelope.channel, latencyMs: envelope.latencyMs)
            enforceRoleAdminTokenPolicy(for: envelope.value.role)
            applyPortalPayload(envelope.value)
            let updatedSession = AuthSessionInfo(
                authenticated: true,
                role: envelope.value.role,
                memberName: envelope.value.memberName,
                origin: envelope.value.origin
            )
            authState = .authenticated(updatedSession)
        } catch let err as StoreAPIError {
            if case .unauthorized = err {
                wipeSessionToLoginGate(message: "登录状态已过期，请重新验证")
            } else {
                catalogError = err.localizedChineseMessage
                if !silent {
                    showToast(err.localizedChineseMessage, style: .error)
                }
            }
        } catch {
            catalogError = "刷新应用列表失败，请稍后重试"
        }
    }

    private func applyPortalPayload(_ payload: PortalAppsResponse) {
        apps = payload.apps
        healthSummary = payload.healthSummary
        lastRefreshedAt = Date()

        // Reset filter cleanly if selected chip vanished (e.g., last pinned app unpinned)
        let validFilters = Set(filterChips.map(\.filter))
        if !validFilters.contains(selectedFilter) {
            selectedFilter = .all
        }
    }

    public func loadReleases(for slug: String, force: Bool = false) async {
        if !force, releasesBySlug[slug] != nil {
            return
        }
        guard let token = credentials.readSessionToken(), !token.isEmpty else { return }
        guard !loadingReleasesSlugs.contains(slug) else { return }

        loadingReleasesSlugs.insert(slug)
        defer { loadingReleasesSlugs.remove(slug) }

        do {
            let envelope = try await apiClient.fetchAppReleases(slug: slug, sessionToken: token)
            syncChannelState(from: envelope.channel, latencyMs: envelope.latencyMs)
            releasesBySlug[slug] = envelope.value.releases
        } catch let err as StoreAPIError {
            if case .unauthorized = err {
                wipeSessionToLoginGate(message: "登录状态已过期，请重新验证")
            } else {
                showToast(err.localizedChineseMessage, style: .error)
            }
        } catch {
            showToast("加载历史版本失败", style: .error)
        }
    }

    // MARK: - Pin & Local Install Tracking

    public func togglePin(_ app: PortalApp) {
        let nowPinned = pinStore.togglePin(app.slug)
        pinnedSlugs = pinStore.pinnedSlugs
        Haptics.lightTap()
        showToast(nowPinned ? "已置顶「\(app.displayName)」" : "已取消置顶「\(app.displayName)」", style: .info)

        if selectedFilter == .pinned && pinnedSlugs.isEmpty {
            selectedFilter = .all
        }
    }

    public func markCurrentInstalled(_ app: PortalApp) {
        guard let rel = app.currentRelease else { return }
        installTracker.markInstalled(slug: app.slug, buildNumber: rel.buildNumber, version: rel.version)
        installedRecords = installTracker.allRecords()
        Haptics.lightTap()
        showToast("已标记「\(app.displayName)」为 Build \(rel.buildNumber)", style: .success)
    }

    public func clearInstalledRecord(_ app: PortalApp) {
        installTracker.clearRecord(for: app.slug)
        installedRecords = installTracker.allRecords()
        Haptics.lightTap()
    }

    // MARK: - OTA Install Flow

    public func installApp(_ app: PortalApp, specificRelease: ReleaseHistoryItem? = nil) async {
        guard let token = credentials.readSessionToken(), !token.isEmpty else {
            wipeSessionToLoginGate(message: "请先登录小白商店")
            return
        }
        guard installingSlug == nil else { return }

        let wasUpdate = installState(for: app).isUpdateAvailable
        installingSlug = app.slug
        Haptics.mediumImpact()
        defer { installingSlug = nil }

        do {
            let envelope = try await apiClient.createInstallLink(
                slug: app.slug,
                releaseId: specificRelease?.releaseId,
                sessionToken: token
            )
            syncChannelState(from: envelope.channel, latencyMs: envelope.latencyMs)

            guard let installURL = envelope.value.installURL,
                  InstallURLValidator.isValid(installURL) else {
                Haptics.error()
                showToast(StoreAPIError.invalidInstallURL.localizedChineseMessage, style: .error)
                return
            }

            let opened = await UIApplication.shared.open(installURL, options: [:])
            if opened {
                Haptics.success()
                installTracker.markInstalled(
                    slug: app.slug,
                    buildNumber: envelope.value.buildNumber,
                    version: envelope.value.version
                )
                installedRecords = installTracker.allRecords()
                activeInstallGuide = InstallGuideContext(
                    appName: app.displayName,
                    version: envelope.value.version,
                    buildNumber: envelope.value.buildNumber,
                    installURL: installURL,
                    channelName: envelope.channel.displayName,
                    isUpdate: wasUpdate
                )
            } else {
                Haptics.error()
                showToast("未能唤起系统安装弹窗，请重试", style: .error)
            }
        } catch let err as StoreAPIError {
            Haptics.error()
            if case .unauthorized = err {
                wipeSessionToLoginGate(message: "登录状态已过期，请重新验证")
            } else {
                showToast(err.localizedChineseMessage, style: .error)
            }
        } catch {
            Haptics.error()
            showToast("签发安装链接失败，请检查网络", style: .error)
        }
    }

    public func retryInstallGuide(_ context: InstallGuideContext) async {
        guard InstallURLValidator.isValid(context.installURL) else {
            showToast(StoreAPIError.invalidInstallURL.localizedChineseMessage, style: .error)
            return
        }
        Haptics.lightTap()
        let opened = await UIApplication.shared.open(context.installURL, options: [:])
        if !opened {
            showToast("重新唤起失败，请返回详情页重新点击安装", style: .warning)
        }
    }

    public func canOpenApp(_ app: PortalApp) -> Bool {
        guard let url = AppSchemeValidator.validatedLaunchURL(for: app.urlScheme) else { return false }
        return UIApplication.shared.canOpenURL(url)
    }

    public func openInstalledApp(_ app: PortalApp) {
        guard let url = AppSchemeValidator.validatedLaunchURL(for: app.urlScheme) else { return }
        Haptics.lightTap()
        UIApplication.shared.open(url, options: [:])
    }

    // MARK: - Owner LAN/Tailscale Rollback & Admin Token

    public func saveOwnerAdminToken(_ rawToken: String) {
        let trimmed = rawToken.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            credentials.clearOwnerAdminToken()
            hasOwnerAdminToken = false
            showToast("已清除内网管理员令牌", style: .info)
        } else {
            _ = credentials.saveOwnerAdminToken(trimmed)
            hasOwnerAdminToken = credentials.hasOwnerAdminToken()
            Haptics.success()
            showToast("已安全保存管理员令牌至钥匙串", style: .success)
        }
    }

    public func clearOwnerAdminToken() {
        credentials.clearOwnerAdminToken()
        hasOwnerAdminToken = false
        Haptics.lightTap()
        showToast("已移除内网管理员令牌", style: .info)
    }

    public func rollbackApp(_ app: PortalApp, to release: ReleaseHistoryItem) async {
        guard currentRole.isOwner else { return }
        guard let adminToken = credentials.readOwnerAdminToken(), !adminToken.isEmpty else {
            Haptics.warning()
            showToast(StoreAPIError.adminUnauthorized.localizedChineseMessage, style: .warning)
            return
        }

        rollingBackReleaseId = release.releaseId
        defer { rollingBackReleaseId = nil }

        do {
            let usedChannel = try await apiClient.rollbackApp(
                slug: app.slug,
                releaseId: release.releaseId,
                adminToken: adminToken
            )
            Haptics.success()
            showToast("已通过\(usedChannel.displayName)回滚至 v\(release.version) (B\(release.buildNumber))", style: .success)
            await refreshApps(silent: true)
            await loadReleases(for: app.slug, force: true)
        } catch let err as StoreAPIError {
            Haptics.error()
            showToast(err.localizedChineseMessage, style: .error)
        } catch {
            Haptics.error()
            showToast("回滚操作失败，请确认处于家庭内网或 Tailscale", style: .error)
        }
    }

    // MARK: - Self-Update via FamilyOTAUpdater

    public func checkSelfUpdate(force: Bool) async {
        guard !isCheckingSelfUpdate else { return }
        isCheckingSelfUpdate = true
        defer { isCheckingSelfUpdate = false }

        if force {
            selfUpdater.clearDismissedBuild()
        }
        let found = await selfUpdater.checkIfNeeded(force: force)
        selfUpdateAvailable = found
        if force {
            if let found {
                Haptics.success()
                showToast("发现小白商店新版本 v\(found.latestVersion) (B\(found.latestBuild))", style: .success)
            } else {
                Haptics.lightTap()
                showToast("小白商店已是最新版本 (Build \(storeBuildNumber))", style: .info)
            }
        }
    }

    public func installSelfUpdate() async {
        guard let update = selfUpdateAvailable else { return }
        Haptics.mediumImpact()
        let ok = await selfUpdater.startInstall(update)
        if ok, let url = update.installURL {
            Haptics.success()
            activeInstallGuide = InstallGuideContext(
                appName: "小白商店",
                version: update.latestVersion,
                buildNumber: update.latestBuild,
                installURL: url,
                channelName: activeChannel?.displayName ?? "家庭 OTA",
                isUpdate: true
            )
        } else {
            Haptics.error()
            showToast("无法启动商店自身更新，请稍后重试", style: .error)
        }
    }

    // MARK: - Icon Cache Management

    public func refreshIconCacheSize() async {
        iconCacheBytes = await IconCache.shared.cacheByteSize()
    }

    public func clearIconCache() async {
        await IconCache.shared.clearAll()
        iconCacheBytes = 0
        Haptics.lightTap()
        showToast("已清理应用图标缓存", style: .success)
    }

    // MARK: - Toast Notifications

    public func showToast(_ text: String, style: ToastMessage.Style = .info) {
        toastDismissTask?.cancel()
        withAnimation(.spring(response: 0.34, dampingFraction: 0.82)) {
            toast = ToastMessage(text: text, style: style)
        }
        toastDismissTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(2.8))
            guard !Task.isCancelled else { return }
            await MainActor.run {
                withAnimation(.easeOut(duration: 0.22)) {
                    self?.toast = nil
                }
            }
        }
    }
}
