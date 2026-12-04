import Foundation

/// Persisted JSON save-data model stored in Documents/canary-save.json.
/// Used to prove save-data continuity across in-place iOS OTA upgrades.
public struct CanarySaveData: Codable, Equatable, Sendable {
    public let saveId: String
    public var level: Int
    public var coins: Int
    public var memo: String
    public let createdInBuild: Int
    public var lastModifiedInBuild: Int
    public var buildsSeen: [Int]
    public var updatedAt: String

    public init(
        saveId: String = UUID().uuidString,
        level: Int = 1,
        coins: Int = 100,
        memo: String = "初始测试存档",
        createdInBuild: Int,
        lastModifiedInBuild: Int,
        buildsSeen: [Int],
        updatedAt: String
    ) {
        self.saveId = saveId
        self.level = level
        self.coins = coins
        self.memo = memo
        self.createdInBuild = createdInBuild
        self.lastModifiedInBuild = lastModifiedInBuild
        self.buildsSeen = buildsSeen
        self.updatedAt = updatedAt
    }
}

/// App build identity parsed from Bundle.main.infoDictionary.
public struct CanaryAppIdentity: Sendable {
    public let displayName: String
    public let version: String
    public let buildNumber: Int
    public let rawBuild: String
    public let bundleId: String
    public let teamId: String
    public let buildTag: String
    public let appSlug: String

    public static func current(bundle: Bundle = .main) -> CanaryAppIdentity {
        let info = bundle.infoDictionary ?? [:]
        let version = (info["CFBundleShortVersionString"] as? String) ?? "1.0.0"
        let rawBuild = (info["CFBundleVersion"] as? String) ?? "1"
        let buildNum = Int(rawBuild) ?? 1
        let bundleId = bundle.bundleIdentifier ?? (info["CFBundleIdentifier"] as? String) ?? "com.example.ota.canary"
        let displayName = (info["CFBundleDisplayName"] as? String) ?? "金丝雀 OTA"
        let teamId = (info["OTATeamID"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "TEAMID1234"
        let rawTag = (info["OTABuildTag"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let buildTag = rawTag.isEmpty ? "v\(version) · Build \(buildNum)" : rawTag
        let appSlug = (info["OTAAppSlug"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "canary"

        return CanaryAppIdentity(
            displayName: displayName,
            version: version,
            buildNumber: buildNum,
            rawBuild: rawBuild,
            bundleId: bundleId,
            teamId: teamId,
            buildTag: buildTag,
            appSlug: appSlug
        )
    }

    public var variantLabel: String {
        switch buildNumber {
        case 1:
            return "Build #1 · 基线初始版 (v1)"
        case 2:
            return "Build #2 · 原地升级验证版 (v2)"
        default:
            return "Build #\(buildNumber) · 持续迭代版"
        }
    }
}

/// Manages dual-storage persistence (Documents/canary-save.json + UserDefaults marker).
@MainActor
public final class SaveStore: ObservableObject {
    public static let userDefaultsMarkerKey = "canary_ud_marker"
    public static let saveFilename = "canary-save.json"

    @Published public private(set) var save: CanarySaveData?
    @Published public private(set) var userDefaultsMarker: String?
    @Published public private(set) var lastError: String?
    @Published public private(set) var lastActionMessage: String?

    public let currentBuild: Int
    private let fileURL: URL
    private let defaults: UserDefaults

    public init(
        currentBuild: Int = CanaryAppIdentity.current().buildNumber,
        documentsURL: URL? = nil,
        defaults: UserDefaults = .standard
    ) {
        self.currentBuild = currentBuild
        self.defaults = defaults
        let docs = documentsURL ?? FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first!
        self.fileURL = docs.appendingPathComponent(Self.saveFilename)
        load()
    }

    public var upgradeVerified: Bool {
        guard let save else { return false }
        return save.createdInBuild < currentBuild
    }

    public var userDefaultsMatched: Bool {
        guard let save, let marker = userDefaultsMarker else { return false }
        return marker.hasPrefix(save.saveId + "|")
    }

    public var documentsFileExists: Bool {
        FileManager.default.fileExists(atPath: fileURL.path)
    }

    public func load() {
        lastError = nil
        userDefaultsMarker = defaults.string(forKey: Self.userDefaultsMarkerKey)

        guard FileManager.default.fileExists(atPath: fileURL.path) else {
            save = nil
            return
        }

        do {
            let data = try Data(contentsOf: fileURL)
            var decoded = try JSONDecoder().decode(CanarySaveData.self, from: data)
            if !decoded.buildsSeen.contains(currentBuild) {
                decoded.buildsSeen.append(currentBuild)
                decoded.buildsSeen.sort()
                decoded.updatedAt = Self.isoNow()
                try writeToDisk(decoded)
            }
            save = decoded
        } catch {
            lastError = "读取 Documents 存档失败：\(error.localizedDescription)"
        }
    }

    public func advanceProgress(memo inputMemo: String) {
        lastError = nil
        let trimmedMemo = inputMemo.trimmingCharacters(in: .whitespacesAndNewlines)
        let now = Self.isoNow()

        var updated: CanarySaveData
        if var existing = save {
            existing.level += 1
            existing.coins += 100
            if !trimmedMemo.isEmpty {
                existing.memo = trimmedMemo
            }
            existing.lastModifiedInBuild = currentBuild
            if !existing.buildsSeen.contains(currentBuild) {
                existing.buildsSeen.append(currentBuild)
                existing.buildsSeen.sort()
            }
            existing.updatedAt = now
            updated = existing
        } else {
            updated = CanarySaveData(
                saveId: UUID().uuidString,
                level: 1,
                coins: 100,
                memo: trimmedMemo.isEmpty ? "创建于 Build \(currentBuild) 的测试存档" : trimmedMemo,
                createdInBuild: currentBuild,
                lastModifiedInBuild: currentBuild,
                buildsSeen: [currentBuild],
                updatedAt: now
            )
        }

        do {
            try writeToDisk(updated)
            let marker = "\(updated.saveId)|created=\(updated.createdInBuild)|last=\(updated.lastModifiedInBuild)|level=\(updated.level)"
            defaults.set(marker, forKey: Self.userDefaultsMarkerKey)
            defaults.synchronize()
            userDefaultsMarker = marker
            save = updated
            lastActionMessage = "已写入存档：第 \(updated.level) 关 · \(updated.coins) 金币（Build \(currentBuild)）"
        } catch {
            lastError = "写入存档失败：\(error.localizedDescription)"
        }
    }

    public func resetSave() {
        lastError = nil
        do {
            if FileManager.default.fileExists(atPath: fileURL.path) {
                try FileManager.default.removeItem(at: fileURL)
            }
            defaults.removeObject(forKey: Self.userDefaultsMarkerKey)
            save = nil
            userDefaultsMarker = nil
            lastActionMessage = "已清空本地测试存档"
        } catch {
            lastError = "清空存档失败：\(error.localizedDescription)"
        }
    }

    private func writeToDisk(_ value: CanarySaveData) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let data = try encoder.encode(value)
        try FileManager.default.createDirectory(
            at: fileURL.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        try data.write(to: fileURL, options: [.atomic])
    }

    private static func isoNow() -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.string(from: Date())
    }
}
