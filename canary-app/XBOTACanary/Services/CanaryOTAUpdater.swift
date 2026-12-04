import Foundation
import UIKit

/// Configuration matching ARCHITECTURE_SPEC Section 6 (ready to swap in FamilyOTAUpdater Swift Package).
public struct CanaryOTAConfiguration: Sendable {
    public let appSlug: String
    public let clientToken: String
    public let endpoints: [URL]
    public let channel: String

    public static func fromBundle(_ bundle: Bundle = .main) -> CanaryOTAConfiguration {
        let info = bundle.infoDictionary ?? [:]
        let slug = (info["OTAAppSlug"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "canary"
        let token = (info["OTAClientToken"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let rawEndpoints = (info["OTAEndpoints"] as? [String]) ?? [
            "https://openota.example.com",
            "https://ota.example.com:20000"
        ]
        let urls = rawEndpoints.compactMap { URL(string: $0.trimmingCharacters(in: .whitespacesAndNewlines)) }
        let fallbackURLs = [
            URL(string: "https://openota.example.com")!,
            URL(string: "https://ota.example.com:20000")!
        ]
        return CanaryOTAConfiguration(
            appSlug: slug,
            clientToken: token,
            endpoints: urls.isEmpty ? fallbackURLs : urls,
            channel: "stable"
        )
    }
}

/// JSON payload returned by GET /api/v1/apps/{slug}/check (ARCHITECTURE_SPEC Section 4.2).
public struct CanaryOTAUpdateInfo: Codable, Sendable, Equatable {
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

    enum CodingKeys: String, CodingKey {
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

    public var formattedSize: String {
        ByteCountFormatter.string(fromByteCount: ipaSizeBytes, countStyle: .file)
    }
}

/// Normalized URL origin (scheme, lowercased host, effective TCP port).
public struct CanaryEndpointOrigin: Equatable, Hashable, Sendable {
    public let scheme: String
    public let host: String
    public let port: Int

    public init?(url: URL) {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let rawScheme = components.scheme?.lowercased(),
              let rawHost = components.host?.lowercased(),
              !rawHost.isEmpty
        else {
            return nil
        }

        let resolvedPort: Int
        if let explicitPort = components.port {
            resolvedPort = explicitPort
        } else if rawScheme == "https" {
            resolvedPort = 443
        } else if rawScheme == "http" {
            resolvedPort = 80
        } else {
            return nil
        }

        self.scheme = rawScheme
        self.host = rawHost
        self.port = resolvedPort
    }
}

/// Built-in live OTA update checker with multi-endpoint failover (IPv4 FRP -> IPv6 direct)
/// and strict `itms-services://` install URL origin validation.
@MainActor
public final class CanaryOTAUpdater: ObservableObject {
    @Published public private(set) var availableUpdate: CanaryOTAUpdateInfo?
    @Published public private(set) var isChecking: Bool = false
    @Published public private(set) var statusMessage: String = "等待检查更新"
    @Published public private(set) var activeEndpoint: String?
    @Published public private(set) var lastCheckedAt: Date?

    public let config: CanaryOTAConfiguration
    public let identity: CanaryAppIdentity
    private let session: URLSession

    public init(
        config: CanaryOTAConfiguration = .fromBundle(),
        identity: CanaryAppIdentity = .current()
    ) {
        self.config = config
        self.identity = identity
        let sessionConfig = URLSessionConfiguration.ephemeral
        sessionConfig.timeoutIntervalForRequest = 8
        sessionConfig.timeoutIntervalForResource = 12
        sessionConfig.requestCachePolicy = .reloadIgnoringLocalCacheData
        self.session = URLSession(configuration: sessionConfig)
    }

    /// Strictly validate `itms-services://?action=download-manifest&url=<percent-encoded https://...>`.
    /// Rejects non-itms-services schemes, non-empty host/userinfo/fragment, unexpected paths,
    /// parameter injection (!= 2 '&'-separated query segments), non-HTTPS inner URLs,
    /// inner userinfo/fragment/path traversal, or inner origins not in configured `allowedEndpoints`.
    public static func isValidInstallURL(_ url: URL, allowedEndpoints: [URL]) -> Bool {
        let allowedOrigins = Set(allowedEndpoints.compactMap(CanaryEndpointOrigin.init(url:)))
        guard !allowedOrigins.isEmpty else { return false }

        guard let outer = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return false
        }
        guard outer.scheme?.lowercased() == "itms-services" else {
            return false
        }
        guard (outer.host ?? "").isEmpty,
              outer.port == nil,
              outer.user == nil,
              outer.password == nil,
              outer.fragment == nil
        else {
            return false
        }
        guard outer.path.isEmpty || outer.path == "/" else {
            return false
        }
        guard let rawQuery = outer.percentEncodedQuery, !rawQuery.isEmpty else {
            return false
        }

        let segments = rawQuery.split(separator: "&", omittingEmptySubsequences: false)
        guard segments.count == 2 else {
            return false
        }

        var actionMatched = false
        var encodedInnerURL: String?

        for segment in segments {
            guard let eqIdx = segment.firstIndex(of: "=") else {
                return false
            }
            let key = String(segment[..<eqIdx])
            let rawValue = String(segment[segment.index(after: eqIdx)...])
            if key == "action" {
                if actionMatched || rawValue != "download-manifest" {
                    return false
                }
                actionMatched = true
            } else if key == "url" {
                if encodedInnerURL != nil || rawValue.isEmpty || rawValue.contains("#") {
                    return false
                }
                encodedInnerURL = rawValue
            } else {
                return false
            }
        }

        guard actionMatched,
              let rawInner = encodedInnerURL,
              let decodedInner = rawInner.removingPercentEncoding,
              !decodedInner.isEmpty,
              let inner = URLComponents(string: decodedInner),
              let innerURL = inner.url
        else {
            return false
        }

        guard inner.scheme?.lowercased() == "https",
              inner.user == nil,
              inner.password == nil,
              inner.fragment == nil,
              let innerHost = inner.host,
              !innerHost.isEmpty,
              !inner.path.isEmpty,
              !inner.path.split(separator: "/").contains("..")
        else {
            return false
        }

        guard let innerOrigin = CanaryEndpointOrigin(url: innerURL) else {
            return false
        }
        return allowedOrigins.contains(innerOrigin)
    }

    public func validateInstallURL(_ url: URL?) -> Bool {
        guard let url else { return false }
        return Self.isValidInstallURL(url, allowedEndpoints: config.endpoints)
    }

    @discardableResult
    public func checkForUpdates(manual: Bool = false) async -> CanaryOTAUpdateInfo? {
        if isChecking { return availableUpdate }
        if config.clientToken.isEmpty {
            statusMessage = "未注入 OTAClientToken（本地离线测试模式，发包时将自动注入）"
            availableUpdate = nil
            return nil
        }

        isChecking = true
        statusMessage = "正在连接家庭 OTA 服务检查新版本..."
        defer {
            isChecking = false
            lastCheckedAt = Date()
        }

        var lastFailure = "网络暂不可达"

        for endpoint in config.endpoints {
            guard var components = URLComponents(
                url: endpoint.appendingPathComponent("api/v1/apps/\(config.appSlug)/check"),
                resolvingAgainstBaseURL: false
            ) else {
                continue
            }
            components.queryItems = [
                URLQueryItem(name: "build", value: String(identity.buildNumber)),
                URLQueryItem(name: "version", value: identity.version),
                URLQueryItem(name: "channel", value: config.channel)
            ]
            guard let requestURL = components.url else { continue }

            var request = URLRequest(url: requestURL)
            request.httpMethod = "GET"
            request.setValue(config.clientToken, forHTTPHeaderField: "X-App-Token")
            request.setValue("application/json", forHTTPHeaderField: "Accept")

            do {
                let (data, response) = try await session.data(for: request)
                guard let http = response as? HTTPURLResponse else {
                    lastFailure = "无效响应"
                    continue
                }
                if http.statusCode == 200 {
                    let info = try JSONDecoder().decode(CanaryOTAUpdateInfo.self, from: data)
                    if info.updateAvailable && info.latestBuild > identity.buildNumber {
                        guard validateInstallURL(info.installURL) else {
                            availableUpdate = nil
                            lastFailure = "安装链接来源未通过安全校验"
                            continue
                        }
                        activeEndpoint = endpoint.absoluteString
                        availableUpdate = info
                        statusMessage = "发现新版本 v\(info.latestVersion) (Build \(info.latestBuild))，可一键原地升级"
                    } else {
                        activeEndpoint = endpoint.absoluteString
                        availableUpdate = nil
                        statusMessage = "当前已是最新版本（Build \(identity.buildNumber)）"
                    }
                    return info
                } else if http.statusCode == 401 {
                    lastFailure = "客户端鉴权未通过 (HTTP 401)"
                    break
                } else {
                    // Treat 403 / 404 / 5xx as retryable failover to the next configured endpoint.
                    lastFailure = "服务端返回 HTTP \(http.statusCode)"
                }
            } catch {
                lastFailure = error.localizedDescription
            }
        }

        if manual {
            statusMessage = "暂时无法连接更新服务：\(lastFailure)"
        } else {
            statusMessage = "自动检查已跳过（\(lastFailure)）"
        }
        return nil
    }

    @discardableResult
    public func startInstall(_ update: CanaryOTAUpdateInfo) async -> Bool {
        guard let url = update.installURL, validateInstallURL(url) else {
            statusMessage = "安装链接安全校验未通过，已拒绝打开"
            return false
        }
        statusMessage = "正在唤起系统安装器，请点击“安装”并等待原地升级..."
        return await withCheckedContinuation { continuation in
            UIApplication.shared.open(url, options: [:]) { success in
                continuation.resume(returning: success)
            }
        }
    }
}
