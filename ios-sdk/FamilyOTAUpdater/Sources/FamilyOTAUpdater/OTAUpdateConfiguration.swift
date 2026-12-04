import Foundation

/// Configuration for `FamilyOTAUpdater`.
///
/// Defaults target the Xiaobai Family OTA dual public endpoints:
/// 1. FRP IPv4 (`https://openota.example.com`) — primary for all Wi-Fi / IPv4 networks
/// 2. IPv6 Direct (`https://ota.example.com:20000`) — automatic failover on 5G / IPv6 networks
public struct OTAUpdateConfiguration: Sendable, Equatable {
    /// Default ordered endpoints for automatic primary → fallback failover.
    public static let defaultEndpoints: [URL] = [
        URL(string: "https://openota.example.com")!,
        URL(string: "https://ota.example.com:20000")!,
    ]

    /// Registered app slug on the OTA server (e.g. `"mygame"`, `"canary"`).
    public let appSlug: String

    /// App-scoped read-only client token sent via the `X-App-Token` HTTP header.
    public let clientToken: String

    /// Ordered base URLs attempted sequentially on network / TLS / 5xx failures.
    public let endpoints: [URL]

    /// Release channel queried by the client (default `"stable"`).
    public let channel: String

    /// Minimum interval in seconds between non-forced update checks (default `1800` = 30 minutes).
    public let minimumCheckInterval: TimeInterval

    /// Per-endpoint HTTP request timeout in seconds (default `6.0`).
    public let requestTimeout: TimeInterval

    public init(
        appSlug: String,
        clientToken: String,
        endpoints: [URL] = OTAUpdateConfiguration.defaultEndpoints,
        channel: String = "stable",
        minimumCheckInterval: TimeInterval = 1800,
        requestTimeout: TimeInterval = 6.0
    ) {
        self.appSlug = appSlug
        self.clientToken = clientToken
        self.endpoints = endpoints
        self.channel = channel
        self.minimumCheckInterval = max(0, minimumCheckInterval)
        self.requestTimeout = max(0.1, requestTimeout)
    }
}
