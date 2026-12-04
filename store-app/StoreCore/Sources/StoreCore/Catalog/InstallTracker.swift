import Foundation

public struct InstalledAppRecord: Codable, Sendable, Equatable {
    public let slug: String
    public let buildNumber: Int
    public let version: String
    public let installedAt: Date

    public init(slug: String, buildNumber: Int, version: String, installedAt: Date = Date()) {
        self.slug = slug
        self.buildNumber = buildNumber
        self.version = version
        self.installedAt = installedAt
    }
}

/// Persists locally installed app builds & timestamps in `UserDefaults` (non-sensitive local UI state).
/// For the Store app itself (`com.example.ota.store`), real `Bundle.main` `CFBundleVersion` always takes precedence.
public final class InstallTracker {
    private let defaults: UserDefaults
    private let storageKey: String
    private var records: [String: InstalledAppRecord]

    public init(
        userDefaults: UserDefaults = .standard,
        storageKey: String = "com.example.ota.store.installedRecords.v1"
    ) {
        self.defaults = userDefaults
        self.storageKey = storageKey
        if let data = userDefaults.data(forKey: storageKey),
           let decoded = try? JSONDecoder().decode([String: InstalledAppRecord].self, from: data) {
            self.records = decoded
        } else {
            self.records = [:]
        }
    }

    public func allRecords() -> [String: InstalledAppRecord] {
        records
    }

    public func trackedBuildsMap() -> [String: Int] {
        records.mapValues(\.buildNumber)
    }

    public func record(for slug: String) -> InstalledAppRecord? {
        records[slug]
    }

    public func markInstalled(
        slug: String,
        buildNumber: Int,
        version: String,
        at date: Date = Date()
    ) {
        records[slug] = InstalledAppRecord(
            slug: slug,
            buildNumber: buildNumber,
            version: version,
            installedAt: date
        )
        persist()
    }

    public func clearRecord(for slug: String) {
        records.removeValue(forKey: slug)
        persist()
    }

    public func clearAll() {
        records.removeAll()
        defaults.removeObject(forKey: storageKey)
    }

    private func persist() {
        if let data = try? JSONEncoder().encode(records) {
            defaults.set(data, forKey: storageKey)
        }
    }
}
