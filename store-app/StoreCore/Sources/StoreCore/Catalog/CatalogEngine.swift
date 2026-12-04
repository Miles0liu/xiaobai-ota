import Foundation

// MARK: - Formatting Utilities

public enum StoreFormatting {
    public static func parseISO8601(_ raw: String) -> Date? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }

        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fractional.date(from: trimmed) {
            return date
        }

        let standard = ISO8601DateFormatter()
        standard.formatOptions = [.withInternetDateTime]
        if let date = standard.date(from: trimmed) {
            return date
        }

        let fallback = DateFormatter()
        fallback.locale = Locale(identifier: "en_US_POSIX")
        fallback.timeZone = TimeZone(secondsFromGMT: 0)
        fallback.dateFormat = "yyyy-MM-dd HH:mm:ss"
        return fallback.date(from: trimmed)
    }

    public static func byteSizeString(_ bytes: Int64) -> String {
        guard bytes > 0 else { return "未知体积" }
        let formatter = ByteCountFormatter()
        formatter.allowedUnits = [.useKB, .useMB, .useGB]
        formatter.countStyle = .file
        formatter.includesUnit = true
        formatter.isAdaptive = true
        return formatter.string(fromByteCount: bytes)
    }

    public static func relativeDateString(_ isoString: String, now: Date = Date()) -> String {
        guard let date = parseISO8601(isoString) else {
            return isoString.isEmpty ? "刚刚" : isoString
        }
        return relativeDateString(date, now: now)
    }

    public static func relativeDateString(_ date: Date, now: Date = Date()) -> String {
        let elapsed = now.timeIntervalSince(date)
        if elapsed < 60 {
            return "刚刚"
        }
        if elapsed < 3600 {
            return "\(Int(elapsed / 60)) 分钟前"
        }
        if elapsed < 86400 {
            return "\(Int(elapsed / 3600)) 小时前"
        }
        if elapsed < 86400 * 7 {
            return "\(Int(elapsed / 86400)) 天前"
        }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "M月d日"
        return formatter.string(from: date)
    }

    public static func fullDateTimeString(_ isoString: String) -> String {
        guard let date = parseISO8601(isoString) else {
            return isoString
        }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "yyyy-MM-dd HH:mm"
        return formatter.string(from: date)
    }

    public static func shortDateString(_ isoString: String) -> String {
        guard let date = parseISO8601(isoString) else {
            return isoString
        }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "yyyy-MM-dd"
        return formatter.string(from: date)
    }
}

// MARK: - Catalog Engine (20-30+ Apps Scale Filtering, Categorization, Sorting & Updates)

public enum CatalogEngine {
    /// Smart fallback category inference when backend sends `other` or omits category.
    public static func inferCategory(
        slug: String,
        displayName: String,
        bundleId: String,
        subtitle: String = ""
    ) -> StoreCategory {
        let haystack = "\(slug) \(displayName) \(bundleId) \(subtitle)".lowercased()

        let gameKeywords = [
            "mygame", "game", "puzzle", "chess", "poker", "mahjong", "rpg", "arcade",
            "喵喵", "游戏", "三消", "斗地主", "庄园", "棋牌", "消消", "冒险", "战棋",
        ]
        if gameKeywords.contains(where: { haystack.contains($0) }) {
            return .game
        }

        let mediaKeywords = [
            "music", "audio", "video", "movie", "player", "radio", "podcast", "tv", "cinema", "photo",
            "音乐", "影音", "视频", "播放", "电台", "相册", "听歌", "电影", "剧",
        ]
        if mediaKeywords.contains(where: { haystack.contains($0) }) {
            return .media
        }

        let productivityKeywords = [
            "note", "doc", "docs", "flow", "task", "todo", "work", "calendar", "mail", "reader", "markdown", "code", "dev",
            "笔记", "效率", "待办", "文档", "日程", "工作", "阅读", "清单",
        ]
        if productivityKeywords.contains(where: { haystack.contains($0) }) {
            return .productivity
        }

        let lifeKeywords = [
            "life", "home", "cook", "recipe", "health", "fit", "weather", "travel", "baby", "pet", "family", "budget", "ledger",
            "生活", "菜谱", "健康", "运动", "记账", "天气", "家居", "出行", "育儿",
        ]
        if lifeKeywords.contains(where: { haystack.contains($0) }) {
            return .life
        }

        let utilityKeywords = [
            "canary", "store", "ota", "tool", "util", "helper", "net", "ping", "scan", "qr", "vpn", "proxy", "docker", "monitor",
            "金丝雀", "商店", "工具", "测速", "助手", "扫描", "监控", "网络", "运维",
        ]
        if utilityKeywords.contains(where: { haystack.contains($0) }) {
            return .utility
        }

        return .other
    }

    /// Determines whether an app counts as "recently updated" (within `recentWindowDays` or has a pending update).
    public static func isRecentlyUpdated(
        _ app: PortalApp,
        installState: AppInstallState,
        now: Date = Date(),
        recentWindowDays: Int = 7
    ) -> Bool {
        if installState.isUpdateAvailable {
            return true
        }
        guard let createdDate = app.currentRelease?.createdDate else {
            return false
        }
        let cutoff = now.addingTimeInterval(-TimeInterval(recentWindowDays) * 86400)
        return createdDate >= cutoff
    }

    /// Computes horizontal filter chips with live counts tailored to the user's role & catalog size.
    public static func buildFilterChips(
        apps: [PortalApp],
        pinnedSlugs: Set<String>,
        role: UserRole,
        installStateProvider: (PortalApp) -> AppInstallState,
        now: Date = Date()
    ) -> [FilterChipItem] {
        var chips: [FilterChipItem] = [
            FilterChipItem(filter: .all, count: apps.count),
        ]

        let pinnedCount = apps.filter { pinnedSlugs.contains($0.slug) }.count
        if pinnedCount > 0 {
            chips.append(FilterChipItem(filter: .pinned, count: pinnedCount))
        }

        let recentCount = apps.filter {
            isRecentlyUpdated($0, installState: installStateProvider($0), now: now)
        }.count
        if recentCount > 0 {
            chips.append(FilterChipItem(filter: .recent, count: recentCount))
        }

        // Standard categories (always display core categories that have apps, plus keep clean ordering)
        let categoryOrder: [StoreCategory] = [.game, .productivity, .media, .utility, .life, .other]
        for cat in categoryOrder {
            let count = apps.filter { $0.resolvedCategory == cat }.count
            if count > 0 {
                chips.append(FilterChipItem(filter: .category(cat), count: count))
            }
        }

        if role.isOwner {
            let ownerOnlyCount = apps.filter { $0.audience == .ownerOnly }.count
            if ownerOnlyCount > 0 {
                chips.append(FilterChipItem(filter: .ownerOnly, count: ownerOnlyCount))
            }
        }

        return chips
    }

    /// Filters and sorts the catalog for 20–30+ apps scale.
    public static func filterAndSort(
        apps: [PortalApp],
        query: String,
        filter: CatalogFilter,
        sort: CatalogSortMode,
        pinnedSlugs: Set<String>,
        installStateProvider: (PortalApp) -> AppInstallState,
        now: Date = Date()
    ) -> [PortalApp] {
        let trimmedQuery = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()

        let filtered = apps.filter { app in
            // 1. Apply active filter chip
            let matchesChip: Bool
            switch filter {
            case .all:
                matchesChip = true
            case .pinned:
                matchesChip = pinnedSlugs.contains(app.slug)
            case .recent:
                matchesChip = isRecentlyUpdated(app, installState: installStateProvider(app), now: now)
            case .category(let cat):
                matchesChip = app.resolvedCategory == cat
            case .ownerOnly:
                matchesChip = app.audience == .ownerOnly
            }
            guard matchesChip else { return false }

            // 2. Apply instant search across title, slug, bundleId, subtitle, category, release notes
            guard !trimmedQuery.isEmpty else { return true }
            let tokens = trimmedQuery.split(whereSeparator: \.isWhitespace).map(String.init)
            let searchableFields = [
                app.displayName.lowercased(),
                app.slug.lowercased(),
                app.bundleId.lowercased(),
                app.subtitle.lowercased(),
                app.resolvedCategory.displayTitle.lowercased(),
                app.resolvedCategory.rawValue.lowercased(),
                (app.currentRelease?.releaseNotes ?? "").lowercased(),
                (app.currentRelease?.version ?? "").lowercased(),
            ].joined(separator: " ")

            return tokens.allSatisfy { searchableFields.contains($0) }
        }

        return filtered.sorted { lhs, rhs in
            let lhsPinned = pinnedSlugs.contains(lhs.slug)
            let rhsPinned = pinnedSlugs.contains(rhs.slug)
            let lhsDate = lhs.currentRelease?.createdDate ?? .distantPast
            let rhsDate = rhs.currentRelease?.createdDate ?? .distantPast
            let lhsSize = lhs.currentRelease?.ipaSizeBytes ?? 0
            let rhsSize = rhs.currentRelease?.ipaSizeBytes ?? 0

            switch sort {
            case .pinnedRecent:
                if lhsPinned != rhsPinned { return lhsPinned }
                let lhsUpdate = installStateProvider(lhs).isUpdateAvailable
                let rhsUpdate = installStateProvider(rhs).isUpdateAvailable
                if lhsUpdate != rhsUpdate { return lhsUpdate }
                if lhsDate != rhsDate { return lhsDate > rhsDate }
                return lhs.displayName.localizedStandardCompare(rhs.displayName) == .orderedAscending

            case .newest:
                if lhsDate != rhsDate { return lhsDate > rhsDate }
                if lhsPinned != rhsPinned { return lhsPinned }
                return lhs.displayName.localizedStandardCompare(rhs.displayName) == .orderedAscending

            case .name:
                let cmp = lhs.displayName.localizedStandardCompare(rhs.displayName)
                if cmp != .orderedSame { return cmp == .orderedAscending }
                return lhs.slug < rhs.slug

            case .size:
                if lhsSize != rhsSize { return lhsSize > rhsSize }
                return lhs.displayName.localizedStandardCompare(rhs.displayName) == .orderedAscending
            }
        }
    }

    /// Selects the editorial Spotlight app for the Discover hero card:
    /// prefers apps flagged `featured == true` with a release (latest first), falling back to the most recently updated app.
    public static func pickFeaturedApp(from apps: [PortalApp]) -> PortalApp? {
        let withReleases = apps.filter { $0.currentRelease != nil }
        guard !withReleases.isEmpty else { return apps.first }

        let featuredCandidates = withReleases.filter(\.featured)
        let pool = featuredCandidates.isEmpty ? withReleases : featuredCandidates

        return pool.max { lhs, rhs in
            let lDate = lhs.currentRelease?.createdDate ?? .distantPast
            let rDate = rhs.currentRelease?.createdDate ?? .distantPast
            if lDate != rDate { return lDate < rDate }
            return (lhs.currentRelease?.buildNumber ?? 0) < (rhs.currentRelease?.buildNumber ?? 0)
        }
    }

    /// Evaluates install state for a single app given locally tracked build info and optional self-app build override.
    public static func installState(
        for app: PortalApp,
        trackedBuild: Int?,
        selfBundleId: String? = nil,
        selfBuildNumber: Int? = nil
    ) -> AppInstallState {
        guard let release = app.currentRelease else {
            return .noRelease
        }

        let effectiveInstalledBuild: Int?
        if let selfBundleId,
           !selfBundleId.isEmpty,
           app.bundleId.lowercased() == selfBundleId.lowercased(),
           let selfBuildNumber,
           selfBuildNumber > 0 {
            effectiveInstalledBuild = selfBuildNumber
        } else {
            effectiveInstalledBuild = trackedBuild
        }

        guard let installed = effectiveInstalledBuild else {
            return .notInstalled
        }
        if release.buildNumber > installed {
            return .updateAvailable(installedBuild: installed, latestBuild: release.buildNumber)
        }
        return .upToDate(installedBuild: installed)
    }

    /// Counts apps with a pending update (plus optional self-update flag if Store isn't already counted in catalog).
    public static func pendingUpdatesCount(
        apps: [PortalApp],
        trackedBuilds: [String: Int],
        selfBundleId: String? = nil,
        selfBuildNumber: Int? = nil,
        hasExternalSelfUpdate: Bool = false
    ) -> Int {
        var storeCountedInCatalog = false
        var count = 0
        for app in apps {
            let state = installState(
                for: app,
                trackedBuild: trackedBuilds[app.slug],
                selfBundleId: selfBundleId,
                selfBuildNumber: selfBuildNumber
            )
            if state.isUpdateAvailable {
                count += 1
                if let selfBundleId, app.bundleId.lowercased() == selfBundleId.lowercased() {
                    storeCountedInCatalog = true
                }
            }
        }
        if hasExternalSelfUpdate && !storeCountedInCatalog {
            count += 1
        }
        return count
    }
}
