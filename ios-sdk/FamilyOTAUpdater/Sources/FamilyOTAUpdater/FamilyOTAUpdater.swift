import Combine
import Foundation

#if canImport(UIKit) && !os(watchOS)
import UIKit
#endif

/// Lightweight, zero-dependency, silent-on-error in-app OTA update manager for private family iOS apps.
///
/// Key guarantees:
/// - **Dual-endpoint automatic failover**: tries `config.endpoints` in order on network, TLS, timeout, 5xx, or captive-portal/malformed responses.
/// - **Silent failure**: offline, timeout, invalid token, malformed JSON, or misconfiguration NEVER surfaces error dialogs.
/// - **Build regression guard**: requires `updateAvailable == true && latestBuild > currentBuild`.
/// - **Strict URL scheme guard**: `startInstall(_:)` only opens validated `itms-services://?action=download-manifest&url=https://...` URLs.
/// - **Persisted throttle & dismiss memory**: namespaced per `appSlug` in `UserDefaults`.
@MainActor
public final class FamilyOTAUpdater: ObservableObject {
    public typealias URLOpener = @MainActor @Sendable (URL) async -> Bool

    /// Pending update ready to present to the user, or `nil` when up-to-date, dismissed, or unavailable.
    @Published public private(set) var availableUpdate: OTAUpdateInfo?

    /// Whether a network check is currently in flight.
    @Published public private(set) var isChecking: Bool = false

    /// Set to `true` after `startInstall(_:)` successfully hands off the `itms-services://` URL to iOS,
    /// allowing UI components to show the calm post-tap install hint.
    @Published public private(set) var didRequestInstall: Bool = false

    public let config: OTAUpdateConfiguration
    public let currentBuild: Int
    public let currentVersion: String

    private let urlSession: URLSession
    private let ownsURLSession: Bool
    private let userDefaults: UserDefaults
    private let now: @Sendable () -> Date
    private let urlOpener: URLOpener

    private var lastCheckKey: String {
        "com.example.familyota.\(config.appSlug).lastCheckTimestamp"
    }

    private var dismissedBuildKey: String {
        "com.example.familyota.\(config.appSlug).dismissedBuild"
    }

    public init(
        config: OTAUpdateConfiguration,
        bundle: Bundle = .main,
        currentBuild: Int? = nil,
        currentVersion: String? = nil,
        urlSession: URLSession? = nil,
        userDefaults: UserDefaults = .standard,
        now: @escaping @Sendable () -> Date = Date.init,
        urlOpener: URLOpener? = nil
    ) {
        self.config = config
        self.currentBuild = currentBuild ?? Self.readBuildNumber(from: bundle)
        self.currentVersion = currentVersion ?? Self.readShortVersion(from: bundle)
        if let urlSession {
            self.urlSession = urlSession
            self.ownsURLSession = false
        } else {
            self.urlSession = Self.makeDefaultSession(timeout: config.requestTimeout)
            self.ownsURLSession = true
        }
        self.userDefaults = userDefaults
        self.now = now
        self.urlOpener = urlOpener ?? Self.defaultURLOpener
    }

    deinit {
        if ownsURLSession {
            urlSession.finishTasksAndInvalidate()
        }
    }

    /// Checks the OTA server for a newer build, respecting `minimumCheckInterval` unless `force == true`.
    ///
    /// Never throws and never surfaces errors; returns `nil` silently when offline, timed out,
    /// misconfigured, already up-to-date, or dismissed for this build.
    @discardableResult
    public func checkIfNeeded(force: Bool = false) async -> OTAUpdateInfo? {
        guard !isChecking else {
            return availableUpdate
        }
        guard Self.isValidConfiguration(config) else {
            availableUpdate = nil
            didRequestInstall = false
            return nil
        }

        let currentTimestamp = now().timeIntervalSince1970
        if !force, config.minimumCheckInterval > 0,
           let lastTimestamp = userDefaults.object(forKey: lastCheckKey) as? Double {
            let elapsed = currentTimestamp - lastTimestamp
            if elapsed >= 0 && elapsed < config.minimumCheckInterval {
                return availableUpdate
            }
        }

        isChecking = true
        defer { isChecking = false }

        let outcome = await fetchUpdateAcrossEndpoints()
        switch outcome {
        case .decoded(let info):
            userDefaults.set(now().timeIntervalSince1970, forKey: lastCheckKey)
            return applyEvaluatedUpdate(info)
        case .clientRejected:
            userDefaults.set(now().timeIntervalSince1970, forKey: lastCheckKey)
            return nil
        case .unreachable:
            return nil
        }
    }

    /// Validates that `update.installURL` uses the `itms-services` scheme with a strict
    /// `action=download-manifest&url=https://...` query whose manifest origin matches one of
    /// `config.endpoints`, then invokes the URL opener (`UIApplication.shared.open` on iOS).
    @discardableResult
    public func startInstall(_ update: OTAUpdateInfo) async -> Bool {
        guard Self.isValidInstallURL(update.installURL, allowedEndpoints: config.endpoints),
              let url = update.installURL else {
            return false
        }
        let opened = await urlOpener(url)
        if opened {
            didRequestInstall = true
        }
        return opened
    }

    /// Dismisses the prompt for `update` ("稍后再说") and remembers `update.latestBuild`
    /// so the same build will not re-prompt unless `forceUpdate == true` or a newer build is released.
    public func dismiss(_ update: OTAUpdateInfo) {
        if !update.forceUpdate {
            userDefaults.set(update.latestBuild, forKey: dismissedBuildKey)
        }
        if availableUpdate?.latestBuild == update.latestBuild || availableUpdate == nil {
            availableUpdate = nil
            didRequestInstall = false
        }
    }

    /// Clears any remembered dismissed build (useful if the host app provides a manual "检查更新" button).
    public func clearDismissedBuild() {
        userDefaults.removeObject(forKey: dismissedBuildKey)
    }

    /// Strictly validates an OTA install URL structure to prevent URL scheme hijacking,
    /// parameter pollution, unencoded `&` truncation, userinfo spoofing, or fragment smuggling.
    ///
    /// Required format:
    /// `itms-services://?action=download-manifest&url=https%3A%2F%2F...`
    public static func isValidInstallURL(_ url: URL?) -> Bool {
        parseValidatedManifestOrigin(from: url) != nil
    }

    /// Strictly validates an OTA install URL structure AND pins the inner HTTPS manifest URL's
    /// normalized `(scheme, host, effectivePort)` origin against `allowedEndpoints`.
    public static func isValidInstallURL(_ url: URL?, allowedEndpoints: [URL]) -> Bool {
        guard let manifestOrigin = parseValidatedManifestOrigin(from: url) else {
            return false
        }
        let allowedOrigins = allowedEndpoints.compactMap(NormalizedOrigin.init(url:))
        guard !allowedOrigins.isEmpty else {
            return false
        }
        return allowedOrigins.contains(manifestOrigin)
    }

    // MARK: - Internal Helpers

    private struct NormalizedOrigin: Equatable {
        let scheme: String
        let host: String
        let port: Int

        init?(url: URL) {
            guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
                return nil
            }
            self.init(components: components)
        }

        init?(components: URLComponents) {
            guard components.user == nil,
                  components.password == nil,
                  components.percentEncodedUser == nil,
                  components.percentEncodedPassword == nil,
                  let scheme = components.scheme?.lowercased(),
                  scheme == "https" || scheme == "http",
                  let host = components.host?.lowercased(),
                  !host.isEmpty else {
                return nil
            }
            let defaultPort = (scheme == "https") ? 443 : 80
            let effectivePort = components.port ?? defaultPort
            guard effectivePort > 0 && effectivePort <= 65535 else {
                return nil
            }
            self.scheme = scheme
            self.host = host
            self.port = effectivePort
        }
    }

    private static func parseValidatedManifestOrigin(from url: URL?) -> NormalizedOrigin? {
        guard let url else { return nil }
        guard url.scheme?.lowercased() == "itms-services" else { return nil }
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return nil
        }

        // Strict outer URL authority, path, and fragment checks.
        guard components.user == nil,
              components.password == nil,
              components.percentEncodedUser == nil,
              components.percentEncodedPassword == nil,
              components.port == nil,
              components.fragment == nil,
              components.percentEncodedFragment == nil else {
            return nil
        }
        guard (components.host ?? "").isEmpty,
              (components.percentEncodedHost ?? "").isEmpty else {
            return nil
        }
        guard components.path.isEmpty || components.path == "/",
              components.percentEncodedPath.isEmpty || components.percentEncodedPath == "/" else {
            return nil
        }

        // Enforce exact 2 raw `&`-delimited query segments (rejects unencoded `&sig=...`,
        // trailing `&`, empty segments, duplicate parameters, and extra query parameters).
        guard let rawQuery = components.percentEncodedQuery, !rawQuery.isEmpty else {
            return nil
        }
        let rawSegments = rawQuery.split(separator: "&", omittingEmptySubsequences: false)
        guard rawSegments.count == 2 else {
            return nil
        }
        var rawKeys = Set<Substring>()
        for segment in rawSegments {
            guard !segment.isEmpty, let eqIndex = segment.firstIndex(of: "=") else {
                return nil
            }
            let key = segment[..<eqIndex]
            let value = segment[segment.index(after: eqIndex)...]
            guard !key.isEmpty, !value.isEmpty else {
                return nil
            }
            rawKeys.insert(key)
        }
        guard rawKeys == ["action", "url"] else {
            return nil
        }

        // Verify parsed queryItems also contain exactly 1 `action=download-manifest` and 1 `url`.
        guard let queryItems = components.queryItems, queryItems.count == 2 else {
            return nil
        }
        let actionItems = queryItems.filter { $0.name == "action" }
        let urlItems = queryItems.filter { $0.name == "url" }
        guard actionItems.count == 1,
              actionItems[0].value == "download-manifest",
              urlItems.count == 1,
              let manifestString = urlItems[0].value,
              !manifestString.isEmpty else {
            return nil
        }

        // Reject whitespace, ASCII control characters, or backslash authority differentials in manifest URL.
        guard manifestString.rangeOfCharacter(from: .whitespacesAndNewlines) == nil,
              !manifestString.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }),
              !manifestString.contains("\\") else {
            return nil
        }

        // Strictly validate inner manifest URL via URLComponents.
        guard let manifestComponents = URLComponents(string: manifestString),
              manifestComponents.url != nil,
              manifestComponents.scheme?.lowercased() == "https",
              manifestComponents.user == nil,
              manifestComponents.password == nil,
              manifestComponents.percentEncodedUser == nil,
              manifestComponents.percentEncodedPassword == nil,
              manifestComponents.fragment == nil,
              manifestComponents.percentEncodedFragment == nil else {
            return nil
        }
        guard let manifestHost = manifestComponents.host?.lowercased(),
              !manifestHost.isEmpty,
              !manifestHost.contains("@"),
              !(manifestComponents.percentEncodedHost ?? "").contains("%") else {
            return nil
        }

        return NormalizedOrigin(components: manifestComponents)
    }

    private enum FetchOutcome {
        case decoded(OTAUpdateInfo)
        case clientRejected
        case unreachable
    }

    private func applyEvaluatedUpdate(_ info: OTAUpdateInfo) -> OTAUpdateInfo? {
        guard info.slug == config.appSlug else {
            availableUpdate = nil
            didRequestInstall = false
            return nil
        }

        // Extra client-side build regression guard.
        guard info.updateAvailable, info.latestBuild > currentBuild else {
            availableUpdate = nil
            didRequestInstall = false
            return nil
        }

        // Never surface an actionable prompt if the server sent a missing, malformed, or untrusted-origin install URL.
        guard Self.isValidInstallURL(info.installURL, allowedEndpoints: config.endpoints) else {
            availableUpdate = nil
            didRequestInstall = false
            return nil
        }

        let dismissedBuild = userDefaults.integer(forKey: dismissedBuildKey)
        if !info.forceUpdate && dismissedBuild == info.latestBuild {
            availableUpdate = nil
            didRequestInstall = false
            return nil
        }

        if availableUpdate?.latestBuild != info.latestBuild || availableUpdate?.releaseId != info.releaseId {
            didRequestInstall = false
        }
        availableUpdate = info
        return info
    }

    private func fetchUpdateAcrossEndpoints() async -> FetchOutcome {
        let decoder = JSONDecoder()

        for endpoint in config.endpoints {
            if Task.isCancelled {
                return .unreachable
            }
            guard let requestURL = makeCheckURL(for: endpoint) else {
                continue
            }

            var request = URLRequest(url: requestURL)
            request.httpMethod = "GET"
            request.timeoutInterval = config.requestTimeout
            request.cachePolicy = .reloadIgnoringLocalCacheData
            request.setValue(config.clientToken, forHTTPHeaderField: "X-App-Token")
            request.setValue("application/json", forHTTPHeaderField: "Accept")

            do {
                let (data, response) = try await urlSession.data(for: request)
                guard let httpResponse = response as? HTTPURLResponse else {
                    continue
                }

                switch httpResponse.statusCode {
                case 200:
                    if let decoded = try? decoder.decode(OTAUpdateInfo.self, from: data) {
                        return .decoded(decoded)
                    }
                    // Malformed JSON (e.g. captive portal HTML) -> try next endpoint silently.
                    continue
                case 401:
                    // Definitive auth / token rejection -> stop immediately and fail silently.
                    return .clientRejected
                case 403, 404, 408, 429, 500...599:
                    // Transient proxy / FRP edge / server error -> fail over to next endpoint.
                    continue
                default:
                    continue
                }
            } catch {
                if Task.isCancelled {
                    return .unreachable
                }
                // Network / DNS / TLS / timeout error -> fail over to next endpoint.
                continue
            }
        }

        return .unreachable
    }

    func makeCheckURL(for endpoint: URL) -> URL? {
        guard let scheme = endpoint.scheme?.lowercased(),
              scheme == "https" || scheme == "http",
              let host = endpoint.host,
              !host.isEmpty else {
            return nil
        }

        guard var components = URLComponents(url: endpoint, resolvingAgainstBaseURL: false) else {
            return nil
        }
        let basePath = components.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let checkPath = "api/v1/apps/\(config.appSlug)/check"
        components.path = basePath.isEmpty ? "/\(checkPath)" : "/\(basePath)/\(checkPath)"
        components.queryItems = [
            URLQueryItem(name: "build", value: String(currentBuild)),
            URLQueryItem(name: "version", value: currentVersion),
            URLQueryItem(name: "channel", value: config.channel),
        ]
        return components.url
    }

    private static func isValidConfiguration(_ config: OTAUpdateConfiguration) -> Bool {
        let slug = config.appSlug
        guard !slug.isEmpty,
              slug.count <= 64,
              !slug.contains("/"),
              !slug.contains("\\"),
              !slug.contains(".."),
              !slug.contains("?"),
              !slug.contains("#"),
              slug.rangeOfCharacter(from: .whitespacesAndNewlines) == nil else {
            return false
        }
        guard !config.clientToken.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return false
        }
        guard !config.endpoints.isEmpty else {
            return false
        }
        return true
    }

    private static func readBuildNumber(from bundle: Bundle) -> Int {
        let raw = bundle.object(forInfoDictionaryKey: "CFBundleVersion")
        if let intValue = raw as? Int {
            return intValue
        }
        if let numberValue = raw as? NSNumber {
            return numberValue.intValue
        }
        if let stringValue = raw as? String,
           let parsed = Int(stringValue.trimmingCharacters(in: .whitespacesAndNewlines)) {
            return parsed
        }
        return 0
    }

    private static func readShortVersion(from bundle: Bundle) -> String {
        if let version = bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String,
           !version.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return version
        }
        return "0.0.0"
    }

    private static func makeDefaultSession(timeout: TimeInterval) -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = timeout
        configuration.timeoutIntervalForResource = timeout
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.urlCache = nil
        configuration.httpCookieStorage = nil
        configuration.httpShouldSetCookies = false
        return URLSession(configuration: configuration)
    }

    private static let defaultURLOpener: URLOpener = { url in
        #if canImport(UIKit) && !os(watchOS)
        return await UIApplication.shared.open(url, options: [:])
        #else
        _ = url
        return false
        #endif
    }
}
