import Foundation

/// Update metadata returned by `GET /api/v1/apps/{slug}/check`.
public struct OTAUpdateInfo: Codable, Sendable, Equatable {
    public let slug: String
    public let displayName: String
    public let bundleId: String
    public let currentBuild: Int?
    public let latestVersion: String
    public let latestBuild: Int
    public let updateAvailable: Bool
    public let forceUpdate: Bool
    public let releaseId: String?
    public let releaseNotes: String
    public let ipaSizeBytes: Int64
    public let publishedAt: String?
    public let manifestURL: URL?
    public let installURL: URL?
    public let expiresAt: String?

    public init(
        slug: String,
        displayName: String,
        bundleId: String,
        currentBuild: Int? = nil,
        latestVersion: String,
        latestBuild: Int,
        updateAvailable: Bool,
        forceUpdate: Bool = false,
        releaseId: String? = nil,
        releaseNotes: String = "",
        ipaSizeBytes: Int64 = 0,
        publishedAt: String? = nil,
        manifestURL: URL? = nil,
        installURL: URL? = nil,
        expiresAt: String? = nil
    ) {
        self.slug = slug
        self.displayName = displayName
        self.bundleId = bundleId
        self.currentBuild = currentBuild
        self.latestVersion = latestVersion
        self.latestBuild = latestBuild
        self.updateAvailable = updateAvailable
        self.forceUpdate = forceUpdate
        self.releaseId = releaseId
        self.releaseNotes = releaseNotes
        self.ipaSizeBytes = ipaSizeBytes
        self.publishedAt = publishedAt
        self.manifestURL = manifestURL
        self.installURL = installURL
        self.expiresAt = expiresAt
    }

    private enum CodingKeys: String, CodingKey {
        case slug
        case displayName = "display_name"
        case bundleId = "bundle_id"
        case currentBuild = "current_build"
        case latestVersion = "latest_version"
        case latestBuild = "latest_build"
        case updateAvailable = "update_available"
        case forceUpdate = "force_update"
        case releaseId = "release_id"
        case releaseNotes = "release_notes"
        case ipaSizeBytes = "ipa_size_bytes"
        case publishedAt = "published_at"
        case manifestURL = "manifest_url"
        case installURL = "install_url"
        case expiresAt = "expires_at"
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let slug = try container.decode(String.self, forKey: .slug)
        let latestBuild = try container.decode(Int.self, forKey: .latestBuild)
        let updateAvailable = try container.decode(Bool.self, forKey: .updateAvailable)

        self.slug = slug
        self.displayName = try container.decodeIfPresent(String.self, forKey: .displayName) ?? slug
        self.bundleId = try container.decodeIfPresent(String.self, forKey: .bundleId) ?? ""
        self.currentBuild = try container.decodeIfPresent(Int.self, forKey: .currentBuild)
        self.latestVersion = try container.decodeIfPresent(String.self, forKey: .latestVersion) ?? ""
        self.latestBuild = latestBuild
        self.updateAvailable = updateAvailable
        self.forceUpdate = try container.decodeIfPresent(Bool.self, forKey: .forceUpdate) ?? false
        self.releaseId = try container.decodeIfPresent(String.self, forKey: .releaseId)
        self.releaseNotes = try container.decodeIfPresent(String.self, forKey: .releaseNotes) ?? ""
        self.ipaSizeBytes = try container.decodeIfPresent(Int64.self, forKey: .ipaSizeBytes) ?? 0
        self.publishedAt = try container.decodeIfPresent(String.self, forKey: .publishedAt)
        self.manifestURL = Self.decodeOptionalURL(from: container, forKey: .manifestURL)
        self.installURL = Self.decodeOptionalURL(from: container, forKey: .installURL)
        self.expiresAt = try container.decodeIfPresent(String.self, forKey: .expiresAt)
    }

    private static func decodeOptionalURL(
        from container: KeyedDecodingContainer<CodingKeys>,
        forKey key: CodingKeys
    ) -> URL? {
        guard let raw = try? container.decodeIfPresent(String.self, forKey: key) else {
            return nil
        }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        return URL(string: trimmed)
    }
}
