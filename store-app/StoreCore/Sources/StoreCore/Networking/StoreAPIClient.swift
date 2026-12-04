import Foundation

// MARK: - API Errors

public enum StoreAPIError: Error, Sendable, Equatable {
    case unauthorized(message: String)
    case rateLimited(retryAfterSeconds: Int?)
    case adminLanOnly
    case adminUnauthorized
    case invalidInstallURL
    case serverError(statusCode: Int, message: String)
    case allChannelsUnreachable
    case invalidResponse

    public var localizedChineseMessage: String {
        switch self {
        case .unauthorized(let message):
            return message.isEmpty ? "登录状态已过期，请重新验证" : message
        case .rateLimited(let retry):
            if let retry, retry > 0 {
                return "尝试次数过多，请约 \(max(1, retry / 60)) 分钟后再试"
            }
            return "尝试次数过多，请稍后再试"
        case .adminLanOnly:
            return "回滚操作仅限家庭内网或 Tailscale 使用"
        case .adminUnauthorized:
            return "内网管理员令牌无效或未配置，请在「我的」中设置"
        case .invalidInstallURL:
            return "安装链接安全校验未通过，已拦截打开"
        case .serverError(_, let message):
            return message.isEmpty ? "服务暂时异常，请稍后重试" : message
        case .allChannelsUnreachable:
            return "所有通道暂不可达，请检查网络连接后下拉重试"
        case .invalidResponse:
            return "服务器响应格式异常，请稍后重试"
        }
    }
}

public struct LoginResult: Sendable, Equatable {
    public let sessionToken: String
    public let sessionInfo: AuthSessionInfo
    public let channel: OTAChannel
}

public struct APIResponseEnvelope<T: Sendable>: Sendable {
    public let value: T
    public let channel: OTAChannel
    public let latencyMs: Int
}

// MARK: - Cross-Channel Store API Client

/// Ephemeral-session HTTP client that manually attaches `Cookie: xb_ota_session=<token>`
/// so a single Keychain-backed session works seamlessly across all 4 allowlisted `example.com` channels
/// (`ota.example.com`, `ota-t.example.com`, `ota.example.com:20000`, `openota.example.com`) with automatic failover.
public actor StoreAPIClient {
    private let session: URLSession
    private let ownsSession: Bool
    private let requestTimeout: TimeInterval
    private let probeTimeout: TimeInterval

    private var policy: ChannelPolicy
    private var activeChannel: OTAChannel?
    private var probeResults: [OTAChannel: ChannelProbeResult] = [:]

    public init(
        policy: ChannelPolicy = .auto,
        requestTimeout: TimeInterval = 8.0,
        probeTimeout: TimeInterval = 2.4,
        urlSession: URLSession? = nil
    ) {
        self.policy = policy
        self.requestTimeout = max(0.5, requestTimeout)
        self.probeTimeout = max(0.3, probeTimeout)
        if let urlSession {
            self.session = urlSession
            self.ownsSession = false
        } else {
            self.session = Self.makeEphemeralSession(timeout: requestTimeout)
            self.ownsSession = true
        }
    }

    deinit {
        if ownsSession {
            session.finishTasksAndInvalidate()
        }
    }

    public func currentPolicy() -> ChannelPolicy {
        policy
    }

    public func setPolicy(_ newPolicy: ChannelPolicy) {
        policy = newPolicy
        if let best = ChannelSelector.selectBestChannel(from: Array(probeResults.values), policy: newPolicy) {
            activeChannel = best.channel
        } else {
            activeChannel = newPolicy.defaultOrder.first
        }
    }

    public func currentActiveChannel() -> OTAChannel? {
        activeChannel
    }

    public func currentProbeResults() -> [OTAChannel: ChannelProbeResult] {
        probeResults
    }

    // MARK: - Multi-Channel Latency Probing

    @discardableResult
    public func probeAllChannels() async -> [ChannelProbeResult] {
        let sessionRef = self.session
        let timeout = self.probeTimeout

        let results: [ChannelProbeResult] = await withTaskGroup(of: ChannelProbeResult.self) { group in
            for channel in OTAChannel.allCases {
                group.addTask {
                    await Self.probeSingleChannel(channel, session: sessionRef, timeout: timeout)
                }
            }
            var collected: [ChannelProbeResult] = []
            for await result in group {
                collected.append(result)
            }
            return collected
        }

        for result in results {
            probeResults[result.channel] = result
        }
        if let best = ChannelSelector.selectBestChannel(from: results, policy: policy) {
            activeChannel = best.channel
        }
        return OTAChannel.allCases.compactMap { probeResults[$0] }
    }

    private static func probeSingleChannel(
        _ channel: OTAChannel,
        session: URLSession,
        timeout: TimeInterval
    ) async -> ChannelProbeResult {
        let url = channel.baseURL.appendingPathComponent("healthz")
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = timeout
        req.cachePolicy = .reloadIgnoringLocalCacheData
        req.setValue("application/json", forHTTPHeaderField: "Accept")

        let start = Date()
        do {
            let (data, response) = try await session.data(for: req)
            let elapsedMs = max(1, Int(Date().timeIntervalSince(start) * 1000))
            guard let http = response as? HTTPURLResponse,
                  http.statusCode == 200,
                  let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  (json["status"] as? String)?.lowercased() == "ok" else {
                return ChannelProbeResult(channel: channel, reachable: false, latencyMs: nil)
            }
            return ChannelProbeResult(channel: channel, reachable: true, latencyMs: elapsedMs)
        } catch {
            return ChannelProbeResult(channel: channel, reachable: false, latencyMs: nil)
        }
    }

    // MARK: - Auth API

    public func loginWithPIN(_ pin: String) async throws -> LoginResult {
        let body = try JSONSerialization.data(withJSONObject: ["pin": pin])
        return try await performAuthRequest(
            path: "/api/v1/auth/login",
            body: body,
            unauthorizedMessage: "访问码不正确，请重试"
        )
    }

    public func loginWithMagicToken(_ token: String) async throws -> LoginResult {
        let body = try JSONSerialization.data(withJSONObject: ["token": token])
        return try await performAuthRequest(
            path: "/api/v1/auth/magic",
            body: body,
            unauthorizedMessage: "邀请链接无效或已失效，请向主人重新获取"
        )
    }

    public func fetchMe(sessionToken: String) async throws -> APIResponseEnvelope<AuthSessionInfo> {
        try await executeWithFailover(
            method: "GET",
            path: "/api/v1/auth/me",
            sessionToken: sessionToken,
            body: nil,
            decodeAs: AuthSessionInfo.self
        )
    }

    public func logout(sessionToken: String) async {
        let candidates = ChannelSelector.orderedCandidates(
            activeChannel: activeChannel,
            policy: policy,
            probeResults: probeResults
        )
        for channel in candidates {
            guard let url = buildURL(channel: channel, path: "/api/v1/auth/logout") else { continue }
            var req = makeRequest(url: url, method: "POST", sessionToken: sessionToken, body: nil)
            req.timeoutInterval = min(requestTimeout, 4.0)
            if let (_, resp) = try? await session.data(for: req),
               let http = resp as? HTTPURLResponse,
               (200...299).contains(http.statusCode) {
                return
            }
        }
    }

    // MARK: - Portal Data API

    public func fetchPortalApps(sessionToken: String) async throws -> APIResponseEnvelope<PortalAppsResponse> {
        try await executeWithFailover(
            method: "GET",
            path: "/api/v1/portal/apps",
            sessionToken: sessionToken,
            body: nil,
            decodeAs: PortalAppsResponse.self
        )
    }

    public func fetchAppReleases(
        slug: String,
        sessionToken: String
    ) async throws -> APIResponseEnvelope<PortalAppReleasesResponse> {
        let encodedSlug = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? slug
        return try await executeWithFailover(
            method: "GET",
            path: "/api/v1/portal/apps/\(encodedSlug)/releases",
            sessionToken: sessionToken,
            body: nil,
            decodeAs: PortalAppReleasesResponse.self
        )
    }

    public func createInstallLink(
        slug: String,
        releaseId: String? = nil,
        sessionToken: String
    ) async throws -> APIResponseEnvelope<InstallLinkResponse> {
        let encodedSlug = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? slug
        let payload: [String: Any] = releaseId.map { ["release_id": $0] } ?? [:]
        let body = try JSONSerialization.data(withJSONObject: payload)

        let envelope = try await executeWithFailover(
            method: "POST",
            path: "/api/v1/portal/apps/\(encodedSlug)/install-link",
            sessionToken: sessionToken,
            body: body,
            decodeAs: InstallLinkResponse.self
        )

        guard InstallURLValidator.isValid(envelope.value.installURL) else {
            throw StoreAPIError.invalidInstallURL
        }
        return envelope
    }

    // MARK: - Owner LAN/Tailscale Rollback API

    public func rollbackApp(
        slug: String,
        releaseId: String,
        adminToken: String
    ) async throws -> OTAChannel {
        let trimmedToken = adminToken.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedToken.isEmpty else {
            throw StoreAPIError.adminUnauthorized
        }

        let encodedSlug = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? slug
        let body = try JSONSerialization.data(withJSONObject: ["release_id": releaseId])
        let channels = ChannelSelector.orderedAdminChannels(activeChannel: activeChannel)

        var sawForbidden = false
        var lastServerError: StoreAPIError?

        for channel in channels {
            guard let url = buildURL(channel: channel, path: "/api/v1/admin/apps/\(encodedSlug)/rollback") else {
                continue
            }
            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            req.timeoutInterval = requestTimeout
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.setValue("Bearer \(trimmedToken)", forHTTPHeaderField: "Authorization")
            req.setValue("application/json", forHTTPHeaderField: "Accept")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = body

            do {
                let (data, resp) = try await session.data(for: req)
                guard let http = resp as? HTTPURLResponse else { continue }
                switch http.statusCode {
                case 200...299:
                    return channel
                case 401:
                    throw StoreAPIError.adminUnauthorized
                case 403:
                    sawForbidden = true
                    continue
                case 400, 404, 409:
                    let msg = Self.extractErrorDetail(from: data) ?? "回滚失败，目标版本不可用"
                    lastServerError = .serverError(statusCode: http.statusCode, message: msg)
                    continue
                default:
                    continue
                }
            } catch let apiError as StoreAPIError {
                throw apiError
            } catch {
                continue
            }
        }

        if let lastServerError {
            throw lastServerError
        }
        if sawForbidden {
            throw StoreAPIError.adminLanOnly
        }
        throw StoreAPIError.adminLanOnly
    }

    // MARK: - Core Failover Execution

    private func performAuthRequest(
        path: String,
        body: Data,
        unauthorizedMessage: String
    ) async throws -> LoginResult {
        let candidates = ChannelSelector.orderedCandidates(
            activeChannel: activeChannel,
            policy: policy,
            probeResults: probeResults
        )
        let decoder = JSONDecoder()

        for channel in candidates {
            guard let url = buildURL(channel: channel, path: path) else { continue }
            let req = makeRequest(url: url, method: "POST", sessionToken: nil, body: body)
            let start = Date()

            do {
                let (data, resp) = try await session.data(for: req)
                guard let http = resp as? HTTPURLResponse else { continue }
                let latencyMs = max(1, Int(Date().timeIntervalSince(start) * 1000))

                switch http.statusCode {
                case 200...299:
                    guard let cookieToken = CookieParser.extractSessionToken(from: http),
                          let sessionInfo = try? decoder.decode(AuthSessionInfo.self, from: data) else {
                        // Captive portal or malformed proxy response -> try next channel
                        continue
                    }
                    activeChannel = channel
                    probeResults[channel] = ChannelProbeResult(channel: channel, reachable: true, latencyMs: latencyMs)
                    return LoginResult(sessionToken: cookieToken, sessionInfo: sessionInfo, channel: channel)

                case 401:
                    activeChannel = channel
                    throw StoreAPIError.unauthorized(message: unauthorizedMessage)

                case 429:
                    let retryHeader = http.value(forHTTPHeaderField: "Retry-After").flatMap(Int.init)
                    throw StoreAPIError.rateLimited(retryAfterSeconds: retryHeader)

                case 403, 404, 408, 500...599:
                    markUnreachable(channel)
                    continue

                default:
                    continue
                }
            } catch let apiError as StoreAPIError {
                throw apiError
            } catch {
                if Task.isCancelled { throw error }
                markUnreachable(channel)
                continue
            }
        }

        throw StoreAPIError.allChannelsUnreachable
    }

    private func executeWithFailover<T: Decodable & Sendable>(
        method: String,
        path: String,
        sessionToken: String,
        body: Data?,
        decodeAs type: T.Type
    ) async throws -> APIResponseEnvelope<T> {
        let candidates = ChannelSelector.orderedCandidates(
            activeChannel: activeChannel,
            policy: policy,
            probeResults: probeResults
        )
        let decoder = JSONDecoder()
        var lastJSONError: StoreAPIError?

        for channel in candidates {
            guard let url = buildURL(channel: channel, path: path) else { continue }
            let req = makeRequest(url: url, method: method, sessionToken: sessionToken, body: body)
            let start = Date()

            do {
                let (data, resp) = try await session.data(for: req)
                guard let http = resp as? HTTPURLResponse else { continue }
                let latencyMs = max(1, Int(Date().timeIntervalSince(start) * 1000))

                switch http.statusCode {
                case 200...299:
                    if let decoded = try? decoder.decode(T.self, from: data) {
                        activeChannel = channel
                        probeResults[channel] = ChannelProbeResult(channel: channel, reachable: true, latencyMs: latencyMs)
                        return APIResponseEnvelope(value: decoded, channel: channel, latencyMs: latencyMs)
                    }
                    // Captive portal / malformed JSON -> try next channel
                    markUnreachable(channel)
                    continue

                case 401:
                    // Definitive session expiration -> immediately return to Login Gate without failing over.
                    throw StoreAPIError.unauthorized(message: "登录会话已过期，请重新验证")

                case 429:
                    let retryHeader = http.value(forHTTPHeaderField: "Retry-After").flatMap(Int.init)
                    throw StoreAPIError.rateLimited(retryAfterSeconds: retryHeader)

                case 403, 404, 408, 500...599:
                    if http.statusCode == 404, let detail = Self.extractErrorDetail(from: data) {
                        lastJSONError = .serverError(statusCode: 404, message: detail)
                    }
                    // Fail over to next healthy channel on 403 / 404 / 408 / 5xx!
                    markUnreachable(channel)
                    continue

                default:
                    if let detail = Self.extractErrorDetail(from: data) {
                        lastJSONError = .serverError(statusCode: http.statusCode, message: detail)
                    }
                    continue
                }
            } catch let apiError as StoreAPIError {
                throw apiError
            } catch {
                if Task.isCancelled { throw error }
                markUnreachable(channel)
                continue
            }
        }

        if let lastJSONError {
            throw lastJSONError
        }
        throw StoreAPIError.allChannelsUnreachable
    }

    private func markUnreachable(_ channel: OTAChannel) {
        probeResults[channel] = ChannelProbeResult(channel: channel, reachable: false, latencyMs: nil)
    }

    private func buildURL(channel: OTAChannel, path: String) -> URL? {
        let trimmed = path.hasPrefix("/") ? path : "/\(path)"
        return URL(string: channel.originString + trimmed)
    }

    private func makeRequest(
        url: URL,
        method: String,
        sessionToken: String?,
        body: Data?
    ) -> URLRequest {
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.timeoutInterval = requestTimeout
        req.cachePolicy = .reloadIgnoringLocalCacheData
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            req.httpBody = body
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        if let sessionToken, !sessionToken.isEmpty {
            req.setValue("\(CookieParser.sessionCookieName)=\(sessionToken)", forHTTPHeaderField: "Cookie")
        }
        return req
    }

    private static func extractErrorDetail(from data: Data) -> String? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let detail = obj["detail"] as? String else {
            return nil
        }
        let trimmed = detail.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    private static func makeEphemeralSession(timeout: TimeInterval) -> URLSession {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = timeout
        cfg.timeoutIntervalForResource = max(timeout * 1.5, 12.0)
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        cfg.urlCache = nil
        cfg.httpCookieStorage = nil
        cfg.httpShouldSetCookies = false
        return URLSession(configuration: cfg)
    }
}
