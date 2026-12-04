import Foundation

/// Human-friendly Chinese copy and formatting utilities shared by SwiftUI and UIKit surfaces.
public enum OTAUpdateFormatting {
    public static let saveAssuranceBadge = "存档自动保留"
    public static let saveAssuranceDetail = "原地无损升级，游戏进度、道具与个人设置都会自动保留，无需卸载旧版。"
    public static let installButtonTitle = "立即升级"
    public static let retryInstallButtonTitle = "重新弹出安装提示"
    public static let dismissButtonTitle = "稍后再说"
    public static let doneButtonTitle = "我知道了"
    public static let postTapInstallHint = "请在系统弹窗中点「安装」，返回桌面即可看到更新进度"
    public static let defaultReleaseNotes = "本次更新包含体验优化与问题修复。"

    /// Formats a friendly version headline, e.g. `"发现新版本 v1.0 (Build 5)"`.
    public static func versionHeadline(for update: OTAUpdateInfo) -> String {
        let trimmed = update.latestVersion.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            return "发现新版本 (Build \(update.latestBuild))"
        }
        let versionPart = trimmed.lowercased().hasPrefix("v") ? trimmed : "v\(trimmed)"
        return "发现新版本 \(versionPart) (Build \(update.latestBuild))"
    }

    /// Formats a short version badge, e.g. `"v1.0 (Build 5)"`.
    public static func shortVersionLabel(for update: OTAUpdateInfo) -> String {
        let trimmed = update.latestVersion.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            return "Build \(update.latestBuild)"
        }
        let versionPart = trimmed.lowercased().hasPrefix("v") ? trimmed : "v\(trimmed)"
        return "\(versionPart) (Build \(update.latestBuild))"
    }

    /// Formats IPA size in bytes into a readable string (e.g. `"24.6 MB"`), or `nil` when unknown.
    public static func formattedFileSize(_ bytes: Int64) -> String? {
        guard bytes > 0 else { return nil }
        let formatter = ByteCountFormatter()
        formatter.allowedUnits = [.useKB, .useMB, .useGB]
        formatter.countStyle = .file
        formatter.includesUnit = true
        formatter.isAdaptive = true
        return formatter.string(fromByteCount: bytes)
    }

    /// Returns cleaned release notes or a gentle fallback message.
    public static func normalizedReleaseNotes(for update: OTAUpdateInfo) -> String {
        let trimmed = update.releaseNotes.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? defaultReleaseNotes : trimmed
    }
}
