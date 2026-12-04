import Foundation

// MARK: - Dynamic JSON Value (Sendable)

public enum JSONValue: Codable, Sendable, Equatable {
    case string(String)
    case int(Int)
    case double(Double)
    case bool(Bool)
    case array([JSONValue])
    case object([String: JSONValue])
    case null

    public init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let b = try? container.decode(Bool.self) {
            self = .bool(b)
        } else if let i = try? container.decode(Int.self) {
            self = .int(i)
        } else if let d = try? container.decode(Double.self) {
            self = .double(d)
        } else if let s = try? container.decode(String.self) {
            self = .string(s)
        } else if let a = try? container.decode([JSONValue].self) {
            self = .array(a)
        } else if let o = try? container.decode([String: JSONValue].self) {
            self = .object(o)
        } else {
            self = .null
        }
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .string(let s): try container.encode(s)
        case .int(let i): try container.encode(i)
        case .double(let d): try container.encode(d)
        case .bool(let b): try container.encode(b)
        case .array(let a): try container.encode(a)
        case .object(let o): try container.encode(o)
        case .null: try container.encodeNil()
        }
    }

    public var stringValue: String? {
        switch self {
        case .string(let s): return s
        case .int(let i): return String(i)
        case .double(let d): return String(d)
        case .bool(let b): return b ? "true" : "false"
        default: return nil
        }
    }

    public var intValue: Int? {
        switch self {
        case .int(let i): return i
        case .double(let d): return Int(d.rounded())
        case .string(let s): return Int(s.trimmingCharacters(in: .whitespacesAndNewlines))
        default: return nil
        }
    }

    public var boolValue: Bool? {
        switch self {
        case .bool(let b): return b
        case .int(let i): return i != 0
        default: return nil
        }
    }

    public var objectValue: [String: JSONValue]? {
        if case .object(let dict) = self { return dict }
        return nil
    }

    public var arrayValue: [JSONValue]? {
        if case .array(let arr) = self { return arr }
        return nil
    }
}

// MARK: - Health Summary Models

public enum HealthSeverity: String, Codable, Sendable, Equatable, Comparable {
    case ok
    case warning
    case critical

    private var rank: Int {
        switch self {
        case .ok: return 0
        case .warning: return 1
        case .critical: return 2
        }
    }

    public static func < (lhs: HealthSeverity, rhs: HealthSeverity) -> Bool {
        lhs.rank < rhs.rank
    }

    public static func parse(_ raw: String?, daysRemaining: Int? = nil) -> HealthSeverity {
        let lower = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if lower == "critical" || lower == "expired" || lower == "error" || lower == "fail" || lower == "failed" {
            return .critical
        }
        if lower == "warning" || lower == "warn" || lower == "unreachable" || lower == "degraded" {
            return .warning
        }
        if let days = daysRemaining {
            if days <= 7 { return .critical }
            if days <= 30 { return .warning }
        }
        return .ok
    }

    public var displayTitle: String {
        switch self {
        case .ok: return "正常"
        case .warning: return "需关注"
        case .critical: return "紧急预警"
        }
    }
}

public struct HealthSummary: Codable, Sendable, Equatable {
    public let id: Int?
    public let reporter: String
    public let status: String
    public let details: [String: JSONValue]
    public let createdAt: String

    public init(
        id: Int? = nil,
        reporter: String = "",
        status: String = "ok",
        details: [String: JSONValue] = [:],
        createdAt: String = ""
    ) {
        self.id = id
        self.reporter = reporter
        self.status = status
        self.details = details
        self.createdAt = createdAt
    }

    private enum CodingKeys: String, CodingKey {
        case id
        case reporter
        case status
        case details
        case createdAt = "created_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decodeIfPresent(Int.self, forKey: .id)
        self.reporter = try c.decodeIfPresent(String.self, forKey: .reporter) ?? ""
        self.status = try c.decodeIfPresent(String.self, forKey: .status) ?? "ok"
        self.details = try c.decodeIfPresent([String: JSONValue].self, forKey: .details) ?? [:]
        self.createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt) ?? ""
    }

    public func normalized() -> HealthNormalizedReport {
        HealthReportNormalizer.normalize(self)
    }
}

public struct HealthMetricRow: Identifiable, Sendable, Equatable {
    public let id: String
    public let group: String
    public let title: String
    public let subtitle: String
    public let daysRemaining: Int?
    public let severity: HealthSeverity

    public init(
        id: String,
        group: String,
        title: String,
        subtitle: String,
        daysRemaining: Int? = nil,
        severity: HealthSeverity
    ) {
        self.id = id
        self.group = group
        self.title = title
        self.subtitle = subtitle
        self.daysRemaining = daysRemaining
        self.severity = severity
    }

    public var badgeText: String {
        if let days = daysRemaining {
            if days <= 0 {
                return "已过期"
            }
            return "余 \(days) 天"
        }
        return severity.displayTitle
    }
}

public struct HealthNormalizedReport: Sendable, Equatable {
    public let overallSeverity: HealthSeverity
    public let reporter: String
    public let summaryText: String
    public let updatedAt: String
    public let rows: [HealthMetricRow]

    public init(
        overallSeverity: HealthSeverity,
        reporter: String,
        summaryText: String,
        updatedAt: String,
        rows: [HealthMetricRow]
    ) {
        self.overallSeverity = overallSeverity
        self.reporter = reporter
        self.summaryText = summaryText
        self.updatedAt = updatedAt
        self.rows = rows
    }
}

public enum HealthReportNormalizer {
    public static func normalize(_ health: HealthSummary) -> HealthNormalizedReport {
        let details = health.details
        let overall = HealthSeverity.parse(
            details["overall_status"]?.stringValue ?? details["status"]?.stringValue ?? health.status
        )
        let summaryText = details["summary"]?.stringValue
            ?? details["alert_message"]?.stringValue
            ?? details["message"]?.stringValue
            ?? ""
        let updatedAt = details["checked_at"]?.stringValue
            ?? details["reported_at"]?.stringValue
            ?? health.createdAt

        var rows: [HealthMetricRow] = []

        // 1. Apple Signing Certificates (`details.certificates.items`)
        if let certItems = details["certificates"]?.objectValue?["items"]?.arrayValue {
            for (idx, item) in certItems.enumerated() {
                guard let obj = item.objectValue else { continue }
                let name = obj["name"]?.stringValue ?? obj["common_name"]?.stringValue ?? "Apple 签名证书"
                let days = obj["days_remaining"]?.intValue ?? obj["days_left"]?.intValue
                let sev = HealthSeverity.parse(obj["status"]?.stringValue ?? obj["severity"]?.stringValue, daysRemaining: days)
                let expiry = obj["not_after"]?.stringValue ?? obj["expires_at"]?.stringValue ?? ""
                let detail = expiry.isEmpty ? "Mac Keychain 有效签名证书" : "到期 \(StoreFormatting.shortDateString(expiry))"
                rows.append(
                    HealthMetricRow(
                        id: "cert-\(idx)-\(name)",
                        group: "签名证书",
                        title: name,
                        subtitle: detail,
                        daysRemaining: days,
                        severity: sev
                    )
                )
            }
        }

        // 2. Provisioning Profiles (`details.profiles.items`)
        if let profObj = details["profiles"]?.objectValue {
            if let profItems = profObj["items"]?.arrayValue, !profItems.isEmpty {
                let iosItems = profItems.filter { item in
                    guard let obj = item.objectValue else { return false }
                    if let relevant = obj["is_ios_ota_relevant"]?.boolValue {
                        return relevant
                    }
                    return true
                }
                let displayProfiles = iosItems.isEmpty ? profItems : iosItems
                for (idx, item) in displayProfiles.prefix(6).enumerated() {
                    guard let obj = item.objectValue else { continue }
                    let name = obj["name"]?.stringValue ?? obj["app_id_name"]?.stringValue ?? "描述文件"
                    let days = obj["days_remaining"]?.intValue ?? obj["days_left"]?.intValue
                    let sev = HealthSeverity.parse(obj["status"]?.stringValue ?? obj["severity"]?.stringValue, daysRemaining: days)
                    let missing = obj["missing_family_udids"]?.arrayValue?.count ?? 0
                    let sub = missing > 0 ? "缺少 \(missing) 台家庭设备 UDID" : "家庭设备 UDID 覆盖完整"
                    rows.append(
                        HealthMetricRow(
                            id: "profile-\(idx)-\(name)",
                            group: "描述文件",
                            title: name,
                            subtitle: sub,
                            daysRemaining: days,
                            severity: missing > 0 ? max(sev, .warning) : sev
                        )
                    )
                }
            } else if let total = profObj["active_ios_ota_count"]?.intValue ?? profObj["total"]?.intValue {
                let missing = profObj["missing_family_udid_count"]?.intValue ?? 0
                rows.append(
                    HealthMetricRow(
                        id: "profile-summary",
                        group: "描述文件",
                        title: "活跃 iOS 描述文件 (\(total))",
                        subtitle: missing > 0 ? "有 \(missing) 个缺少家庭设备 UDID" : "家庭设备 UDID 全部就绪",
                        daysRemaining: nil,
                        severity: missing > 0 ? .warning : .ok
                    )
                )
            }
        }

        // 3. TLS Certificates (`details.tls.items`)
        if let tlsItems = details["tls"]?.objectValue?["items"]?.arrayValue {
            for (idx, item) in tlsItems.enumerated() {
                guard let obj = item.objectValue else { continue }
                let label = obj["label"]?.stringValue ?? obj["domain"]?.stringValue ?? obj["target"]?.stringValue ?? "TLS 通道"
                let target = obj["target"]?.stringValue ?? ""
                let days = obj["days_remaining"]?.intValue ?? obj["days_left"]?.intValue
                let sev = HealthSeverity.parse(obj["status"]?.stringValue, daysRemaining: days)
                let issuer = obj["issuer"]?.stringValue ?? ""
                let errorMsg = obj["error"]?.stringValue ?? ""
                let sub: String
                if !errorMsg.isEmpty {
                    sub = errorMsg
                } else if !issuer.isEmpty {
                    sub = target.isEmpty ? issuer : "\(target) · \(issuer)"
                } else {
                    sub = target.isEmpty ? "HTTPS 证书链有效" : target
                }
                rows.append(
                    HealthMetricRow(
                        id: "tls-\(idx)-\(label)",
                        group: "通道 TLS",
                        title: label,
                        subtitle: sub,
                        daysRemaining: days,
                        severity: sev
                    )
                )
            }
        }

        // 4. Service Health Probes (`details.services.items`)
        if let svcItems = details["services"]?.objectValue?["items"]?.arrayValue {
            for (idx, item) in svcItems.enumerated() {
                guard let obj = item.objectValue else { continue }
                let label = obj["label"]?.stringValue ?? obj["url"]?.stringValue ?? "服务探针"
                let status = obj["status"]?.stringValue ?? "ok"
                let sev = HealthSeverity.parse(status)
                let latency = obj["latency_ms"]?.intValue
                let err = obj["error"]?.stringValue ?? ""
                let sub: String
                if !err.isEmpty {
                    sub = err
                } else if let latency {
                    sub = "/healthz 正常 · \(latency)ms"
                } else {
                    sub = status == "ok" ? "/healthz 正常" : status
                }
                rows.append(
                    HealthMetricRow(
                        id: "svc-\(idx)-\(label)",
                        group: "服务探针",
                        title: label,
                        subtitle: sub,
                        daysRemaining: nil,
                        severity: sev
                    )
                )
            }
        }

        // 5. Generic fallback (`items`, `checks`, `alerts`, or flat days fields)
        if rows.isEmpty {
            let genericList = details["items"]?.arrayValue
                ?? details["checks"]?.arrayValue
                ?? details["alerts"]?.arrayValue
                ?? []
            for (idx, item) in genericList.enumerated() {
                guard let obj = item.objectValue else { continue }
                let kind = obj["kind"]?.stringValue ?? obj["type"]?.stringValue ?? "系统检查"
                let name = obj["name"]?.stringValue ?? obj["subject"]?.stringValue ?? obj["target"]?.stringValue ?? "巡检项"
                let days = obj["days_remaining"]?.intValue ?? obj["days_left"]?.intValue
                let sev = HealthSeverity.parse(obj["status"]?.stringValue ?? obj["severity"]?.stringValue, daysRemaining: days)
                let msg = obj["message"]?.stringValue ?? ""
                rows.append(
                    HealthMetricRow(
                        id: "gen-\(idx)-\(name)",
                        group: kind,
                        title: name,
                        subtitle: msg.isEmpty ? sev.displayTitle : msg,
                        daysRemaining: days,
                        severity: sev
                    )
                )
            }
        }

        if rows.isEmpty {
            if let certDays = details["cert_days_remaining"]?.intValue {
                rows.append(
                    HealthMetricRow(
                        id: "flat-cert",
                        group: "签名证书",
                        title: details["signing_identity"]?.stringValue ?? "Apple Signing Certificate",
                        subtitle: "本机签名证书",
                        daysRemaining: certDays,
                        severity: HealthSeverity.parse(health.status, daysRemaining: certDays)
                    )
                )
            }
            if let profDays = details["profile_days_remaining"]?.intValue {
                rows.append(
                    HealthMetricRow(
                        id: "flat-profile",
                        group: "描述文件",
                        title: details["profile_name"]?.stringValue ?? "Provisioning Profile",
                        subtitle: "签名描述文件",
                        daysRemaining: profDays,
                        severity: HealthSeverity.parse(health.status, daysRemaining: profDays)
                    )
                )
            }
            if let tlsDays = details["tls_days_remaining"]?.intValue {
                rows.append(
                    HealthMetricRow(
                        id: "flat-tls",
                        group: "通道 TLS",
                        title: details["tls_domain"]?.stringValue ?? "HTTPS TLS",
                        subtitle: "公网传输加密证书",
                        daysRemaining: tlsDays,
                        severity: HealthSeverity.parse(health.status, daysRemaining: tlsDays)
                    )
                )
            }
        }

        if rows.isEmpty {
            rows.append(
                HealthMetricRow(
                    id: "watchdog-overall",
                    group: "巡检摘要",
                    title: health.reporter.isEmpty ? "本机 Watchdog" : health.reporter,
                    subtitle: summaryText.isEmpty ? "证书、描述文件与通道运行正常" : summaryText,
                    daysRemaining: nil,
                    severity: overall
                )
            )
        }

        return HealthNormalizedReport(
            overallSeverity: overall,
            reporter: health.reporter,
            summaryText: summaryText,
            updatedAt: updatedAt,
            rows: rows
        )
    }
}
