import Foundation

// MARK: - Session Cookie Extraction

public enum CookieParser {
    public static let sessionCookieName = "xb_ota_session"

    /// Extracts `xb_ota_session` token value from HTTP response headers across any channel.
    /// Uses `HTTPCookie.cookies(withResponseHeaderFields:for:)` first with a strict header parser fallback
    /// so cross-origin / port-qualified cookies are extracted reliably without touching shared cookie storage.
    public static func extractSessionToken(
        from response: HTTPURLResponse,
        cookieName: String = sessionCookieName
    ) -> String? {
        var stringHeaders: [String: String] = [:]
        for (rawKey, rawVal) in response.allHeaderFields {
            if let k = rawKey as? String, let v = rawVal as? String {
                stringHeaders[k] = v
            }
        }
        return extractSessionToken(fromHeaders: stringHeaders, url: response.url, cookieName: cookieName)
    }

    public static func extractSessionToken(
        fromHeaders headers: [String: String],
        url: URL? = nil,
        cookieName: String = sessionCookieName
    ) -> String? {
        if let url {
            let cookies = HTTPCookie.cookies(withResponseHeaderFields: headers, for: url)
            if let match = cookies.first(where: { $0.name == cookieName }),
               let sanitized = sanitizeCookieValue(match.value) {
                return sanitized
            }
        }

        // Fallback: inspect Set-Cookie header directly (handles case-insensitive keys & comma-joined Set-Cookie values)
        for (key, value) in headers where key.lowercased() == "set-cookie" {
            if let extracted = extractValue(named: cookieName, fromSetCookieHeader: value) {
                return extracted
            }
        }
        return nil
    }

    public static func extractValue(named cookieName: String, fromSetCookieHeader header: String) -> String? {
        let escapedName = NSRegularExpression.escapedPattern(for: cookieName)
        let pattern = "(?:^|[,;\\s])\(escapedName)=([^;,\\s]+)"
        guard let regex = try? NSRegularExpression(pattern: pattern, options: []) else {
            return nil
        }
        let range = NSRange(header.startIndex..<header.endIndex, in: header)
        guard let match = regex.firstMatch(in: header, options: [], range: range),
              match.numberOfRanges >= 2,
              let valueRange = Range(match.range(at: 1), in: header) else {
            return nil
        }
        return sanitizeCookieValue(String(header[valueRange]))
    }

    private static func sanitizeCookieValue(_ raw: String) -> String? {
        var trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.hasPrefix("\"") && trimmed.hasSuffix("\"") && trimmed.count >= 2 {
            trimmed = String(trimmed.dropFirst().dropLast())
        }
        guard !trimmed.isEmpty,
              !trimmed.contains(";"),
              !trimmed.contains("\r"),
              !trimmed.contains("\n") else {
            return nil
        }
        return trimmed
    }
}

// MARK: - Magic Invite Token Extractor

public enum MagicTokenExtractor {
    /// Extracts a family invite magic token from:
    /// - Full invite URLs with `#magic=<token>` (fragment)
    /// - Full invite URLs with `?magic=<token>` (query)
    /// - Deep links `xiaobaistore://magic?token=<token>` or `xiaobaistore://login?magic=<token>`
    /// - Raw token strings pasted from WeChat / Messages (min 8 chars, URL-safe token chars)
    public static func extract(from input: String) -> String? {
        let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }

        // 1. Try parsing as URL if it looks like a URL or contains a scheme
        if let url = URL(string: trimmed), let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
           components.scheme != nil {
            // Check fragment first (#magic=... or #token=...)
            if let fragment = components.fragment, !fragment.isEmpty {
                if let token = extractFromQueryLikeString(fragment) {
                    return token
                }
            }
            // Check query items (?magic=... or ?token=...)
            if let queryItems = components.queryItems {
                for key in ["magic", "token"] {
                    if let val = queryItems.first(where: { $0.name.lowercased() == key })?.value,
                       let valid = validateRawToken(val) {
                        return valid
                    }
                }
            }
            // Check raw query string if URLComponents failed to split unusual characters
            if let rawQuery = components.query, let token = extractFromQueryLikeString(rawQuery) {
                return token
            }
            return nil
        }

        // 2. Try matching embedded URL inside pasted chat message text (e.g. "欢迎使用 https://openota.example.com/#magic=...")
        if let detector = try? NSDataDetector(types: NSTextCheckingResult.CheckingType.link.rawValue) {
            let range = NSRange(trimmed.startIndex..<trimmed.endIndex, in: trimmed)
            let matches = detector.matches(in: trimmed, options: [], range: range)
            for match in matches {
                if let matchedURL = match.url, let token = extract(from: matchedURL.absoluteString) {
                    return token
                }
            }
        }

        // 3. Fallback: inline key=value snippet (`magic=...` or `#magic=...`)
        if trimmed.contains("magic=") || trimmed.contains("token=") {
            if let token = extractFromQueryLikeString(trimmed.trimmingCharacters(in: CharacterSet(charactersIn: "?#"))) {
                return token
            }
        }

        // 4. Raw token string (no whitespace, valid URL-safe token length >= 8)
        return validateRawToken(trimmed)
    }

    private static func extractFromQueryLikeString(_ raw: String) -> String? {
        // Parse safely without setting `percentEncodedQuery` (which traps on unencoded non-ASCII/Unicode).
        for part in raw.split(separator: "&") {
            let kv = part.split(separator: "=", maxSplits: 1)
            if kv.count == 2 {
                let key = kv[0].trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                if key == "magic" || key == "token" {
                    let rawVal = String(kv[1]).removingPercentEncoding ?? String(kv[1])
                    if let valid = validateRawToken(rawVal) {
                        return valid
                    }
                }
            }
        }
        return nil
    }

    private static func validateRawToken(_ candidate: String) -> String? {
        let cleaned = candidate.trimmingCharacters(in: .whitespacesAndNewlines)
        guard cleaned.count >= 8, cleaned.count <= 256 else { return nil }
        guard cleaned.unicodeScalars.allSatisfy(isASCIIURLSafeTokenScalar) else {
            return nil
        }
        return cleaned
    }

    private static func isASCIIURLSafeTokenScalar(_ scalar: UnicodeScalar) -> Bool {
        let v = scalar.value
        return (v >= 0x30 && v <= 0x39) // 0-9
            || (v >= 0x41 && v <= 0x5A) // A-Z
            || (v >= 0x61 && v <= 0x7A) // a-z
            || v == 0x5F                // _
            || v == 0x2D                // -
    }
}

// MARK: - Strict App Custom URL Scheme Validator

public enum AppSchemeValidator {
    /// Comprehensive deny-list of dangerous, system, telecom, browser, and reserved URL schemes
    /// that must NEVER be launched via backend-supplied `url_scheme`.
    public static let blockedSchemes: Set<String> = [
        "http", "https",
        "tel", "telprompt", "callto",
        "sms", "mms", "mailto",
        "facetime", "facetime-audio",
        "javascript", "vbscript", "data", "blob",
        "file", "ftp", "ftps", "about",
        "itms", "itms-services", "itms-apps", "itms-appss", "itms-books",
        "prefs", "app-prefs", "app-settings", "settings",
        "shortcuts", "workflow",
        "calshow", "maps", "webcal", "feed",
        "ssh", "sftp", "smb", "afp", "vnc", "rdp", "ldap", "ldaps",
        "ws", "wss",
        "chrome", "safari",
    ]

    /// Validates a custom app URL scheme and returns a safe launch URL (`<scheme>://`),
    /// blocking dangerous/system/web schemes and malformed input.
    public static func validatedLaunchURL(for rawScheme: String) -> URL? {
        var cleaned = rawScheme.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return nil }

        // Strip ONLY trailing "://" or ":" — never strip leading characters.
        if cleaned.hasSuffix("://") {
            cleaned = String(cleaned.dropLast(3))
        } else if cleaned.hasSuffix(":") {
            cleaned = String(cleaned.dropLast(1))
        }

        // Reject any remaining ":" or "/" (prevents embedded paths, hosts, credentials, or double schemes).
        guard !cleaned.contains(":"), !cleaned.contains("/") else {
            return nil
        }

        // Strict ASCII ^[a-zA-Z][a-zA-Z0-9+.-]{1,31}$ (total length 2...32).
        let scalars = Array(cleaned.unicodeScalars)
        guard scalars.count >= 2, scalars.count <= 32 else { return nil }
        guard isASCIILetter(scalars[0]) else { return nil }
        guard scalars.dropFirst().allSatisfy(isASCIISchemeBody) else { return nil }

        let lower = cleaned.lowercased()
        guard !blockedSchemes.contains(lower) else { return nil }
        return URL(string: "\(lower)://")
    }

    private static func isASCIILetter(_ s: UnicodeScalar) -> Bool {
        let v = s.value
        return (v >= 0x41 && v <= 0x5A) || (v >= 0x61 && v <= 0x7A)
    }

    private static func isASCIISchemeBody(_ s: UnicodeScalar) -> Bool {
        let v = s.value
        return isASCIILetter(s)
            || (v >= 0x30 && v <= 0x39) // 0-9
            || v == 0x2B                // +
            || v == 0x2E                // .
            || v == 0x2D                // -
    }
}

// MARK: - Strict Icon URL Validator

public enum IconURLValidator {
    /// Strictly validates an app icon URL before allowing `IconCache` to perform any network fetch:
    /// - Must use `https`
    /// - No whitespace, control chars, backslash, userinfo, fragment, or percent-encoded host tricks
    /// - Normalized `(scheme, host, port)` origin must exactly match `allowedEndpoints`
    /// - Path must start with `/ota/icon/` and contain no `.`, `..`, `%2e`, `%2f`, or `%5c` traversal segments
    public static func isValid(
        _ url: URL?,
        allowedEndpoints: [URL] = OTAChannel.trustedOrigins
    ) -> Bool {
        guard let url else { return false }
        let rawString = url.absoluteString
        guard !rawString.isEmpty,
              rawString.rangeOfCharacter(from: .whitespacesAndNewlines) == nil,
              !rawString.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }),
              !rawString.contains("\\") else {
            return false
        }

        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              components.scheme?.lowercased() == "https",
              components.user == nil,
              components.password == nil,
              components.percentEncodedUser == nil,
              components.percentEncodedPassword == nil,
              components.fragment == nil,
              components.percentEncodedFragment == nil else {
            return false
        }

        guard let host = components.host?.lowercased(),
              !host.isEmpty,
              !host.contains("@"),
              !(components.percentEncodedHost ?? "").contains("%") else {
            return false
        }

        let decodedPath = components.path
        let encodedPath = components.percentEncodedPath
        guard decodedPath.hasPrefix("/ota/icon/"),
              encodedPath.hasPrefix("/ota/icon/"),
              decodedPath.count > "/ota/icon/".count,
              encodedPath.count > "/ota/icon/".count else {
            return false
        }

        let decodedSegments = decodedPath.split(separator: "/", omittingEmptySubsequences: false)
        if decodedSegments.contains(where: { $0 == "." || $0 == ".." }) {
            return false
        }

        let encodedLower = encodedPath.lowercased()
        if encodedLower.contains("%2e") || encodedLower.contains("%2f") || encodedLower.contains("%5c") {
            return false
        }
        let encodedSegments = encodedLower.split(separator: "/", omittingEmptySubsequences: false)
        if encodedSegments.contains(where: { $0 == "." || $0 == ".." }) {
            return false
        }

        guard let origin = NormalizedOrigin(components: components) else {
            return false
        }
        let allowedOrigins = Set(allowedEndpoints.compactMap(NormalizedOrigin.init(url:)))
        guard !allowedOrigins.isEmpty else {
            return false
        }
        return allowedOrigins.contains(origin)
    }
}

// MARK: - Strict itms-services:// Install URL Validator

public struct NormalizedOrigin: Equatable, Hashable, Sendable {
    public let scheme: String
    public let host: String
    public let port: Int

    public init?(url: URL) {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return nil
        }
        self.init(components: components)
    }

    public init?(components: URLComponents) {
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

public enum InstallURLValidator {
    /// Strictly validates an `itms-services://?action=download-manifest&url=<percent-encoded https://...>` URL
    /// with identical hardening rules to `FamilyOTAUpdater`:
    /// - Outer scheme must be `itms-services`
    /// - Empty outer host, nil user/password/port/fragment, path `""` or `"/"`
    /// - Exactly 2 raw `&`-delimited query segments (`action=download-manifest` and `url=...`) —
    ///   rejects unencoded `&sig=...`, HPP duplicate keys, trailing `&`, or extra parameters
    /// - Decoded inner URL must be `https://` with no userinfo, no fragment, no whitespace/control chars/backslash,
    ///   non-empty path with no `..` traversal, and normalized `(scheme, host, port)` matching `allowedEndpoints`
    public static func isValid(
        _ url: URL?,
        allowedEndpoints: [URL] = OTAChannel.trustedOrigins
    ) -> Bool {
        guard let origin = parseValidatedManifestOrigin(from: url) else {
            return false
        }
        let allowedOrigins = Set(allowedEndpoints.compactMap(NormalizedOrigin.init(url:)))
        guard !allowedOrigins.isEmpty else {
            return false
        }
        return allowedOrigins.contains(origin)
    }

    public static func parseValidatedManifestOrigin(from url: URL?) -> NormalizedOrigin? {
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

        // Enforce exact 2 raw `&`-delimited query segments.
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

        // Reject whitespace, ASCII control chars, or backslash authority differentials.
        guard manifestString.rangeOfCharacter(from: .whitespacesAndNewlines) == nil,
              !manifestString.unicodeScalars.contains(where: { $0.value < 0x20 || $0.value == 0x7F }),
              !manifestString.contains("\\") else {
            return nil
        }

        // Validate inner HTTPS manifest URL strictly.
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
              !(manifestComponents.percentEncodedHost ?? "").contains("%"),
              !manifestComponents.path.isEmpty,
              !manifestComponents.path.split(separator: "/").contains("..") else {
            return nil
        }

        return NormalizedOrigin(components: manifestComponents)
    }
}
