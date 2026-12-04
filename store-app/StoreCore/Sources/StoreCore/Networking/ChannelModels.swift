import Foundation

public enum OTAChannel: String, CaseIterable, Codable, Sendable, Identifiable, Hashable {
    case lan
    case tailscale
    case ipv6
    case frp

    public var id: String { rawValue }

    public var originString: String {
        switch self {
        case .lan: return "https://ota.example.com"
        case .tailscale: return "https://ota-t.example.com"
        case .ipv6: return "https://ota.example.com:20000"
        case .frp: return "https://openota.example.com"
        }
    }

    public var baseURL: URL {
        URL(string: originString)!
    }

    public var displayName: String {
        switch self {
        case .lan: return "家庭内网"
        case .tailscale: return "Tailscale"
        case .ipv6: return "5G 直连"
        case .frp: return "外网通用"
        }
    }

    public var subtitle: String {
        switch self {
        case .lan: return "ota.example.com · 极速局域网"
        case .tailscale: return "ota-t.example.com · 私有加密隧道"
        case .ipv6: return "ota.example.com:20000 · 5G IPv6 直连"
        case .frp: return "openota.example.com · 外网 IPv4 通用"
        }
    }

    public var isInternalAdminCapable: Bool {
        switch self {
        case .lan, .tailscale: return true
        case .ipv6, .frp: return false
        }
    }

    public var symbolName: String {
        switch self {
        case .lan: return "wifi"
        case .tailscale: return "lock.shield.fill"
        case .ipv6: return "antenna.radiowaves.left.and.right"
        case .frp: return "globe"
        }
    }

    public static var trustedOrigins: [URL] {
        allCases.map(\.baseURL)
    }

    public static func fromOrigin(_ rawOrigin: String?) -> OTAChannel? {
        guard let rawOrigin = rawOrigin?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
              !rawOrigin.isEmpty else {
            return nil
        }
        let normalized = rawOrigin.hasSuffix("/") ? String(rawOrigin.dropLast()) : rawOrigin
        return allCases.first { $0.originString.lowercased() == normalized }
    }
}

public enum ChannelPolicy: String, CaseIterable, Codable, Sendable, Identifiable {
    case auto
    case preferIPv6
    case preferFRP

    public var id: String { rawValue }

    public var displayTitle: String {
        switch self {
        case .auto: return "自动优选（推荐）"
        case .preferIPv6: return "优先 5G IPv6 直连"
        case .preferFRP: return "优先外网 FRP 通用"
        }
    }

    public var detailDescription: String {
        switch self {
        case .auto:
            return "在家自动走极速内网，外出优先 5G IPv6 直连并自动容灾至外网通用通道。"
        case .preferIPv6:
            return "优先连接 ota.example.com:20000 高带宽直连通道，不可达时自动切换至外网通用。"
        case .preferFRP:
            return "优先连接 openota.example.com 全网络通用通道，不可达时自动切换至 IPv6 直连。"
        }
    }

    /// Default ordered fallback list when no live probe result is cached yet.
    public var defaultOrder: [OTAChannel] {
        switch self {
        case .auto:
            return [.lan, .tailscale, .ipv6, .frp]
        case .preferIPv6:
            return [.ipv6, .frp, .lan, .tailscale]
        case .preferFRP:
            return [.frp, .ipv6, .lan, .tailscale]
        }
    }
}

public struct ChannelProbeResult: Sendable, Equatable, Identifiable {
    public var id: OTAChannel { channel }
    public let channel: OTAChannel
    public let reachable: Bool
    public let latencyMs: Int?
    public let probedAt: Date

    public init(
        channel: OTAChannel,
        reachable: Bool,
        latencyMs: Int? = nil,
        probedAt: Date = Date()
    ) {
        self.channel = channel
        self.reachable = reachable
        self.latencyMs = latencyMs
        self.probedAt = probedAt
    }
}

public enum ChannelSelector {
    /// Selects the optimal channel given probe results and user policy.
    ///
    /// Rules:
    /// - `.auto`: prefers the fastest reachable internal channel (`.lan` / `.tailscale`) when on home/TS network;
    ///   otherwise among external channels (`.ipv6` / `.frp`), picks `.ipv6` if reachable and either faster
    ///   or within 80ms of `.frp` (since 5G IPv6 direct has much higher IPA throughput), else the fastest reachable.
    /// - `.preferIPv6`: picks `.ipv6` if reachable, else `.frp`, else fastest internal.
    /// - `.preferFRP`: picks `.frp` if reachable, else `.ipv6`, else fastest internal.
    public static func selectBestChannel(
        from probes: [ChannelProbeResult],
        policy: ChannelPolicy
    ) -> ChannelProbeResult? {
        let reachable = probes.filter(\.reachable)
        guard !reachable.isEmpty else { return nil }

        let byChannel = Dictionary(uniqueKeysWithValues: reachable.map { ($0.channel, $0) })
        let latencySort: (ChannelProbeResult, ChannelProbeResult) -> Bool = { lhs, rhs in
            let l = lhs.latencyMs ?? Int.max
            let r = rhs.latencyMs ?? Int.max
            if l != r { return l < r }
            return policy.defaultOrder.firstIndex(of: lhs.channel) ?? 99
                < policy.defaultOrder.firstIndex(of: rhs.channel) ?? 99
        }

        switch policy {
        case .auto:
            let internals = reachable.filter { $0.channel.isInternalAdminCapable }.sorted(by: latencySort)
            if let bestInternal = internals.first {
                return bestInternal
            }
            if let ipv6 = byChannel[.ipv6], let frp = byChannel[.frp] {
                let v6ms = ipv6.latencyMs ?? Int.max
                let frpms = frp.latencyMs ?? Int.max
                if v6ms <= frpms + 80 {
                    return ipv6
                }
                return frp
            }
            return reachable.sorted(by: latencySort).first

        case .preferIPv6:
            for candidate in ChannelPolicy.preferIPv6.defaultOrder {
                if let hit = byChannel[candidate] {
                    return hit
                }
            }
            return reachable.sorted(by: latencySort).first

        case .preferFRP:
            for candidate in ChannelPolicy.preferFRP.defaultOrder {
                if let hit = byChannel[candidate] {
                    return hit
                }
            }
            return reachable.sorted(by: latencySort).first
        }
    }

    /// Computes ordered request failover candidates starting with the current active channel (if any),
    /// then policy-prioritized reachable channels, then remaining fallback channels.
    public static func orderedCandidates(
        activeChannel: OTAChannel?,
        policy: ChannelPolicy,
        probeResults: [OTAChannel: ChannelProbeResult]
    ) -> [OTAChannel] {
        var result: [OTAChannel] = []
        let appendUnique: (OTAChannel) -> Void = { ch in
            if !result.contains(ch) {
                result.append(ch)
            }
        }

        if let active = activeChannel {
            appendUnique(active)
        }

        if let best = selectBestChannel(from: Array(probeResults.values), policy: policy) {
            appendUnique(best.channel)
        }

        // Next add any other known-reachable channels in policy order
        for ch in policy.defaultOrder where probeResults[ch]?.reachable == true {
            appendUnique(ch)
        }

        // Finally ensure all channels in policy order are tried as full failover
        for ch in policy.defaultOrder {
            appendUnique(ch)
        }

        return result
    }

    /// Ordered internal-only channels for Owner Admin operations (LAN & Tailscale).
    public static func orderedAdminChannels(activeChannel: OTAChannel?) -> [OTAChannel] {
        if activeChannel == .tailscale {
            return [.tailscale, .lan]
        }
        return [.lan, .tailscale]
    }
}
