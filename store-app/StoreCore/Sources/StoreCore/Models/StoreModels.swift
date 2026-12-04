import Foundation

// MARK: - User & Auth Models

public enum UserRole: String, Codable, Sendable, Equatable {
    case family
    case owner

    public var displayTitle: String {
        switch self {
        case .family: return "家庭成员"
        case .owner: return "主人 · 管理员"
        }
    }

    public var isOwner: Bool {
        self == .owner
    }
}

public struct AuthSessionInfo: Codable, Sendable, Equatable {
    public let authenticated: Bool
    public let role: UserRole
    public let memberName: String
    public let origin: String?

    public init(
        authenticated: Bool = true,
        role: UserRole,
        memberName: String,
        origin: String? = nil
    ) {
        self.authenticated = authenticated
        self.role = role
        self.memberName = memberName
        self.origin = origin
    }

    private enum CodingKeys: String, CodingKey {
        case authenticated
        case role
        case memberName = "member_name"
        case origin
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.authenticated = try container.decodeIfPresent(Bool.self, forKey: .authenticated) ?? true
        let rawRole = (try container.decodeIfPresent(String.self, forKey: .role) ?? "family").lowercased()
        self.role = UserRole(rawValue: rawRole) ?? .family
        self.memberName = try container.decodeIfPresent(String.self, forKey: .memberName) ?? ""
        self.origin = try container.decodeIfPresent(String.self, forKey: .origin)
    }

    public var effectiveDisplayName: String {
        let trimmed = memberName.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty { return trimmed }
        return role == .owner ? "主人" : "家人"
    }
}

// MARK: - App Category & Audience

public enum AppAudience: String, Codable, Sendable, Equatable {
    case family
    case ownerOnly = "owner_only"

    public var displayTitle: String {
        switch self {
        case .family: return "家庭共享"
        case .ownerOnly: return "仅主人"
        }
    }
}

public enum StoreCategory: String, Codable, CaseIterable, Sendable, Identifiable, Hashable {
    case game
    case productivity
    case media
    case utility
    case life
    case other

    public var id: String { rawValue }

    public var displayTitle: String {
        switch self {
        case .game: return "游戏"
        case .productivity: return "效率"
        case .media: return "影音"
        case .utility: return "工具"
        case .life: return "生活"
        case .other: return "其他"
        }
    }

    public var symbolName: String {
        switch self {
        case .game: return "gamecontroller.fill"
        case .productivity: return "sparkles.rectangle.stack.fill"
        case .media: return "play.tv.fill"
        case .utility: return "wrench.and.screwdriver.fill"
        case .life: return "house.fill"
        case .other: return "square.grid.2x2.fill"
        }
    }
}

// MARK: - Portal App & Releases

public struct ReleaseSummary: Codable, Sendable, Equatable, Hashable {
    public let releaseId: String
    public let version: String
    public let buildNumber: Int
    public let channel: String
    public let signingMethod: String
    public let releaseNotes: String
    public let ipaSizeBytes: Int64
    public let createdAt: String
    public let iconURLString: String?

    public init(
        releaseId: String,
        version: String,
        buildNumber: Int,
        channel: String = "stable",
        signingMethod: String = "debugging",
        releaseNotes: String = "",
        ipaSizeBytes: Int64 = 0,
        createdAt: String = "",
        iconURLString: String? = nil
    ) {
        self.releaseId = releaseId
        self.version = version
        self.buildNumber = buildNumber
        self.channel = channel
        self.signingMethod = signingMethod
        self.releaseNotes = releaseNotes
        self.ipaSizeBytes = ipaSizeBytes
        self.createdAt = createdAt
        self.iconURLString = iconURLString
    }

    private enum CodingKeys: String, CodingKey {
        case releaseId = "release_id"
        case version
        case buildNumber = "build_number"
        case channel
        case signingMethod = "signing_method"
        case releaseNotes = "release_notes"
        case ipaSizeBytes = "ipa_size_bytes"
        case createdAt = "created_at"
        case iconURLString = "icon_url"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.releaseId = try c.decode(String.self, forKey: .releaseId)
        self.version = try c.decodeIfPresent(String.self, forKey: .version) ?? "1.0"
        self.buildNumber = try c.decodeIfPresent(Int.self, forKey: .buildNumber) ?? 0
        self.channel = try c.decodeIfPresent(String.self, forKey: .channel) ?? "stable"
        self.signingMethod = try c.decodeIfPresent(String.self, forKey: .signingMethod) ?? "debugging"
        self.releaseNotes = try c.decodeIfPresent(String.self, forKey: .releaseNotes) ?? ""
        self.ipaSizeBytes = try c.decodeIfPresent(Int64.self, forKey: .ipaSizeBytes) ?? 0
        self.createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt) ?? ""
        self.iconURLString = try c.decodeIfPresent(String.self, forKey: .iconURLString)
    }

    public var iconURL: URL? {
        guard let raw = iconURLString?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else {
            return nil
        }
        return URL(string: raw)
    }

    public var createdDate: Date? {
        StoreFormatting.parseISO8601(createdAt)
    }

    public var signingMethodDisplayName: String {
        switch signingMethod.lowercased() {
        case "debugging": return "开发签名"
        case "release-testing", "ad-hoc": return "Ad-Hoc"
        default: return signingMethod.isEmpty ? "开发签名" : signingMethod
        }
    }
}

public struct PortalApp: Codable, Sendable, Identifiable, Equatable, Hashable {
    public var id: String { slug }

    public let slug: String
    public let displayName: String
    public let bundleId: String
    public let audience: AppAudience
    public let rawCategory: String?
    public let subtitle: String
    public let urlScheme: String
    public let featured: Bool
    public let minSupportedBuild: Int
    public let currentRelease: ReleaseSummary?

    public init(
        slug: String,
        displayName: String,
        bundleId: String,
        audience: AppAudience = .family,
        rawCategory: String? = nil,
        subtitle: String = "",
        urlScheme: String = "",
        featured: Bool = false,
        minSupportedBuild: Int = 0,
        currentRelease: ReleaseSummary? = nil
    ) {
        self.slug = slug
        self.displayName = displayName
        self.bundleId = bundleId
        self.audience = audience
        self.rawCategory = rawCategory
        self.subtitle = subtitle
        self.urlScheme = urlScheme
        self.featured = featured
        self.minSupportedBuild = minSupportedBuild
        self.currentRelease = currentRelease
    }

    private enum CodingKeys: String, CodingKey {
        case slug
        case displayName = "display_name"
        case bundleId = "bundle_id"
        case audience
        case rawCategory = "category"
        case subtitle
        case urlScheme = "url_scheme"
        case featured
        case minSupportedBuild = "min_supported_build"
        case currentRelease = "current_release"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.slug = try c.decode(String.self, forKey: .slug)
        self.displayName = try c.decodeIfPresent(String.self, forKey: .displayName) ?? slug
        self.bundleId = try c.decodeIfPresent(String.self, forKey: .bundleId) ?? ""
        let rawAud = (try c.decodeIfPresent(String.self, forKey: .audience) ?? "family").lowercased()
        self.audience = AppAudience(rawValue: rawAud) ?? .family
        self.rawCategory = try c.decodeIfPresent(String.self, forKey: .rawCategory)
        self.subtitle = (try c.decodeIfPresent(String.self, forKey: .subtitle) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        self.urlScheme = (try c.decodeIfPresent(String.self, forKey: .urlScheme) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        self.featured = try c.decodeIfPresent(Bool.self, forKey: .featured) ?? false
        self.minSupportedBuild = try c.decodeIfPresent(Int.self, forKey: .minSupportedBuild) ?? 0
        self.currentRelease = try c.decodeIfPresent(ReleaseSummary.self, forKey: .currentRelease)
    }

    /// Resolves server category with smart client heuristics when server sends `other` or omits it.
    public var resolvedCategory: StoreCategory {
        if let raw = rawCategory?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
           let explicit = StoreCategory(rawValue: raw),
           explicit != .other {
            return explicit
        }
        return CatalogEngine.inferCategory(slug: slug, displayName: displayName, bundleId: bundleId, subtitle: subtitle)
    }

    /// Clean subtitle fallback: explicit subtitle -> first line of release notes -> category title.
    public var effectiveSubtitle: String {
        if !subtitle.isEmpty {
            return subtitle
        }
        if let notes = currentRelease?.releaseNotes.trimmingCharacters(in: .whitespacesAndNewlines),
           !notes.isEmpty {
            let firstLine = notes.split(whereSeparator: \.isNewline).first.map(String.init) ?? notes
            return firstLine.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return "家庭私有 · \(resolvedCategory.displayTitle)应用"
    }

    /// Validated launch URL for opening an already-installed app when `urlScheme` is configured.
    /// Enforces `AppSchemeValidator` strict ASCII rules and dangerous/system/web scheme deny-list.
    public var launchURL: URL? {
        AppSchemeValidator.validatedLaunchURL(for: urlScheme)
    }
}

public struct PortalAppsResponse: Codable, Sendable, Equatable {
    public let role: UserRole
    public let memberName: String
    public let origin: String?
    public let apps: [PortalApp]
    public let healthSummary: HealthSummary?

    public init(
        role: UserRole,
        memberName: String,
        origin: String? = nil,
        apps: [PortalApp],
        healthSummary: HealthSummary? = nil
    ) {
        self.role = role
        self.memberName = memberName
        self.origin = origin
        self.apps = apps
        self.healthSummary = healthSummary
    }

    private enum CodingKeys: String, CodingKey {
        case role
        case memberName = "member_name"
        case origin
        case apps
        case healthSummary = "health_summary"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rawRole = (try c.decodeIfPresent(String.self, forKey: .role) ?? "family").lowercased()
        self.role = UserRole(rawValue: rawRole) ?? .family
        self.memberName = try c.decodeIfPresent(String.self, forKey: .memberName) ?? ""
        self.origin = try c.decodeIfPresent(String.self, forKey: .origin)
        self.apps = try c.decodeIfPresent([PortalApp].self, forKey: .apps) ?? []
        self.healthSummary = try c.decodeIfPresent(HealthSummary.self, forKey: .healthSummary)
    }
}

public struct ReleaseHistoryItem: Codable, Sendable, Identifiable, Equatable, Hashable {
    public var id: String { releaseId }

    public let releaseId: String
    public let version: String
    public let buildNumber: Int
    public let channel: String
    public let signingMethod: String
    public let releaseNotes: String
    public let ipaSizeBytes: Int64
    public let isCurrent: Bool
    public let revoked: Bool
    public let createdAt: String

    public init(
        releaseId: String,
        version: String,
        buildNumber: Int,
        channel: String = "stable",
        signingMethod: String = "debugging",
        releaseNotes: String = "",
        ipaSizeBytes: Int64 = 0,
        isCurrent: Bool = false,
        revoked: Bool = false,
        createdAt: String = ""
    ) {
        self.releaseId = releaseId
        self.version = version
        self.buildNumber = buildNumber
        self.channel = channel
        self.signingMethod = signingMethod
        self.releaseNotes = releaseNotes
        self.ipaSizeBytes = ipaSizeBytes
        self.isCurrent = isCurrent
        self.revoked = revoked
        self.createdAt = createdAt
    }

    private enum CodingKeys: String, CodingKey {
        case releaseId = "release_id"
        case version
        case buildNumber = "build_number"
        case channel
        case signingMethod = "signing_method"
        case releaseNotes = "release_notes"
        case ipaSizeBytes = "ipa_size_bytes"
        case isCurrent = "is_current"
        case revoked
        case createdAt = "created_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.releaseId = try c.decode(String.self, forKey: .releaseId)
        self.version = try c.decodeIfPresent(String.self, forKey: .version) ?? "1.0"
        self.buildNumber = try c.decodeIfPresent(Int.self, forKey: .buildNumber) ?? 0
        self.channel = try c.decodeIfPresent(String.self, forKey: .channel) ?? "stable"
        self.signingMethod = try c.decodeIfPresent(String.self, forKey: .signingMethod) ?? "debugging"
        self.releaseNotes = try c.decodeIfPresent(String.self, forKey: .releaseNotes) ?? ""
        self.ipaSizeBytes = try c.decodeIfPresent(Int64.self, forKey: .ipaSizeBytes) ?? 0
        self.isCurrent = try c.decodeIfPresent(Bool.self, forKey: .isCurrent) ?? false
        self.revoked = try c.decodeIfPresent(Bool.self, forKey: .revoked) ?? false
        self.createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt) ?? ""
    }

    public var createdDate: Date? {
        StoreFormatting.parseISO8601(createdAt)
    }

    public var signingMethodDisplayName: String {
        switch signingMethod.lowercased() {
        case "debugging": return "开发签名"
        case "release-testing", "ad-hoc": return "Ad-Hoc"
        default: return signingMethod.isEmpty ? "开发签名" : signingMethod
        }
    }
}

public struct PortalAppReleasesResponse: Codable, Sendable, Equatable {
    public let slug: String
    public let displayName: String
    public let bundleId: String
    public let currentReleaseId: String?
    public let releases: [ReleaseHistoryItem]

    private enum CodingKeys: String, CodingKey {
        case slug
        case displayName = "display_name"
        case bundleId = "bundle_id"
        case currentReleaseId = "current_release_id"
        case releases
    }
}

public struct InstallLinkResponse: Codable, Sendable, Equatable {
    public let slug: String
    public let releaseId: String
    public let version: String
    public let buildNumber: Int
    public let manifestURLString: String
    public let installURLString: String
    public let expiresAt: String

    public init(
        slug: String,
        releaseId: String,
        version: String,
        buildNumber: Int,
        manifestURLString: String,
        installURLString: String,
        expiresAt: String
    ) {
        self.slug = slug
        self.releaseId = releaseId
        self.version = version
        self.buildNumber = buildNumber
        self.manifestURLString = manifestURLString
        self.installURLString = installURLString
        self.expiresAt = expiresAt
    }

    private enum CodingKeys: String, CodingKey {
        case slug
        case releaseId = "release_id"
        case version
        case buildNumber = "build_number"
        case manifestURLString = "manifest_url"
        case installURLString = "install_url"
        case expiresAt = "expires_at"
    }

    public var installURL: URL? {
        URL(string: installURLString)
    }

    public var manifestURL: URL? {
        URL(string: manifestURLString)
    }
}

// MARK: - Catalog Browse & Sort Enums

public enum CatalogLayoutMode: String, Codable, Sendable, CaseIterable {
    case list
    case grid

    public var displayTitle: String {
        switch self {
        case .list: return "精致列表"
        case .grid: return "双列宫格"
        }
    }

    public var symbolName: String {
        switch self {
        case .list: return "list.bullet.rectangle.portrait"
        case .grid: return "square.grid.2x2"
        }
    }
}

public enum CatalogSortMode: String, Codable, Sendable, CaseIterable, Identifiable {
    case pinnedRecent
    case newest
    case name
    case size

    public var id: String { rawValue }

    public var displayTitle: String {
        switch self {
        case .pinnedRecent: return "置顶与最新优先"
        case .newest: return "最近更新"
        case .name: return "名称排序"
        case .size: return "包体大小"
        }
    }

    public var symbolName: String {
        switch self {
        case .pinnedRecent: return "pin.fill"
        case .newest: return "clock.arrow.circlepath"
        case .name: return "textformat.abc"
        case .size: return "internaldrive"
        }
    }
}

public enum CatalogFilter: Hashable, Sendable, Identifiable {
    case all
    case pinned
    case recent
    case category(StoreCategory)
    case ownerOnly

    public var id: String {
        switch self {
        case .all: return "all"
        case .pinned: return "pinned"
        case .recent: return "recent"
        case .category(let c): return "cat:\(c.rawValue)"
        case .ownerOnly: return "owner_only"
        }
    }

    public var displayTitle: String {
        switch self {
        case .all: return "全部"
        case .pinned: return "置顶"
        case .recent: return "最近更新"
        case .category(let c): return c.displayTitle
        case .ownerOnly: return "仅主人"
        }
    }

    public var symbolName: String? {
        switch self {
        case .all: return nil
        case .pinned: return "pin.fill"
        case .recent: return "sparkles"
        case .category(let c): return c.symbolName
        case .ownerOnly: return "lock.fill"
        }
    }
}

public struct FilterChipItem: Identifiable, Hashable, Sendable {
    public var id: String { filter.id }
    public let filter: CatalogFilter
    public let count: Int

    public init(filter: CatalogFilter, count: Int) {
        self.filter = filter
        self.count = count
    }
}

public enum AppInstallState: Equatable, Sendable {
    case noRelease
    case notInstalled
    case updateAvailable(installedBuild: Int, latestBuild: Int)
    case upToDate(installedBuild: Int)

    public var ctaTitle: String {
        switch self {
        case .noRelease: return "敬请期待"
        case .notInstalled: return "获取"
        case .updateAvailable: return "更新"
        case .upToDate: return "重装"
        }
    }

    public var detailCTATitle: String {
        switch self {
        case .noRelease: return "暂未发布版本"
        case .notInstalled: return "获取安装"
        case .updateAvailable(_, let latest): return "立即更新 · Build \(latest)"
        case .upToDate: return "重新安装"
        }
    }

    public var isUpdateAvailable: Bool {
        if case .updateAvailable = self { return true }
        return false
    }

    public var isPrimaryHighlighted: Bool {
        switch self {
        case .updateAvailable, .notInstalled: return true
        case .upToDate, .noRelease: return false
        }
    }
}
