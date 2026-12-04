import Foundation
import XCTest
@testable import StoreCore

final class StoreCoreTests: XCTestCase {

    // MARK: - Helpers

    private func makeDate(hoursAgo: Double, from base: Date) -> String {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f.string(from: base.addingTimeInterval(-hoursAgo * 3600))
    }

    private func makeThirtyAppDataset(now: Date) -> [PortalApp] {
        var apps: [PortalApp] = [
            PortalApp(
                slug: "mygame",
                displayName: "示例游戏",
                bundleId: "com.example.mygame",
                audience: .family,
                rawCategory: "other", // Verify smart heuristic maps mygame -> .game
                subtitle: "休闲益智 · 离线单机存档示例",
                urlScheme: "mygame",
                featured: true,
                currentRelease: ReleaseSummary(
                    releaseId: "rel_mygame_b5",
                    version: "1.0",
                    buildNumber: 5,
                    releaseNotes: "新增夜间主题与性能优化",
                    ipaSizeBytes: 558_367_891,
                    createdAt: makeDate(hoursAgo: 2, from: now),
                    iconURLString: "https://ota.example.com:20000/ota/icon/mygame/rel_mygame_b5/512.png?exp=9999&sig=abc"
                )
            ),
            PortalApp(
                slug: "store",
                displayName: "小白商店",
                bundleId: "com.example.ota.store",
                audience: .family,
                rawCategory: "other", // Heuristic -> .utility
                subtitle: "家庭私有应用中心",
                urlScheme: "xiaobaistore",
                featured: false,
                currentRelease: ReleaseSummary(
                    releaseId: "rel_store_b2",
                    version: "1.0.0",
                    buildNumber: 2,
                    releaseNotes: "支持双列宫格与通道优选",
                    ipaSizeBytes: 8_400_000,
                    createdAt: makeDate(hoursAgo: 5, from: now)
                )
            ),
            PortalApp(
                slug: "mymusic",
                displayName: "家庭音乐盒",
                bundleId: "com.example.mymusic",
                audience: .family,
                rawCategory: "other", // Heuristic -> .media
                subtitle: "无损家庭曲库流媒体",
                featured: false,
                currentRelease: ReleaseSummary(
                    releaseId: "rel_music_b12",
                    version: "2.3.1",
                    buildNumber: 12,
                    releaseNotes: "支持 CarPlay 歌词同步与离线缓存",
                    ipaSizeBytes: 64_000_000,
                    createdAt: makeDate(hoursAgo: 12, from: now)
                )
            ),
            PortalApp(
                slug: "canary",
                displayName: "OTA 金丝雀测试",
                bundleId: "com.example.ota.canary",
                audience: .ownerOnly,
                rawCategory: "other", // Heuristic -> .utility
                subtitle: "签名与存档安全验证",
                featured: false,
                currentRelease: ReleaseSummary(
                    releaseId: "rel_canary_b3",
                    version: "1.0.0",
                    buildNumber: 3,
                    releaseNotes: "验证原地升级存档完好",
                    ipaSizeBytes: 2_100_000,
                    createdAt: makeDate(hoursAgo: 1, from: now)
                )
            ),
        ]

        let categories: [String] = ["game", "productivity", "media", "utility", "life"]
        for i in 5...30 {
            let cat = categories[(i - 5) % categories.count]
            let isOwnerOnly = (i % 7 == 0)
            let hoursAgo = Double(i * 14) // spans ~17 days so some are recent (<=7d) and some older
            apps.append(
                PortalApp(
                    slug: "family-app-\(i)",
                    displayName: "家庭应用 \(String(format: "%02d", i))",
                    bundleId: "com.example.app\(i)",
                    audience: isOwnerOnly ? .ownerOnly : .family,
                    rawCategory: cat,
                    subtitle: "第 \(i) 款家庭专属测试应用",
                    featured: false,
                    currentRelease: ReleaseSummary(
                        releaseId: "rel_app\(i)_b\(i)",
                        version: "1.\(i).0",
                        buildNumber: i,
                        releaseNotes: "常规稳定性优化 #\(i)",
                        ipaSizeBytes: Int64(i) * 12_000_000,
                        createdAt: makeDate(hoursAgo: hoursAgo, from: now)
                    )
                )
            )
        }
        return apps
    }

    // MARK: - 1. 30-App Scale Catalog, Search, Category, Pin, Sort & Updates Tests

    func testThirtyAppSearchAndHeuristicCategorization() {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let apps = makeThirtyAppDataset(now: now)
        XCTAssertEqual(apps.count, 30)

        // Verify heuristic fallback categories when server sends "other"
        let bySlug = Dictionary(uniqueKeysWithValues: apps.map { ($0.slug, $0) })
        XCTAssertEqual(bySlug["mygame"]?.resolvedCategory, .game)
        XCTAssertEqual(bySlug["mymusic"]?.resolvedCategory, .media)
        XCTAssertEqual(bySlug["store"]?.resolvedCategory, .utility)
        XCTAssertEqual(bySlug["canary"]?.resolvedCategory, .utility)

        // Search by release notes keyword
        let carplayMatches = CatalogEngine.filterAndSort(
            apps: apps,
            query: "CarPlay 离线",
            filter: .all,
            sort: .pinnedRecent,
            pinnedSlugs: [],
            installStateProvider: { _ in .notInstalled },
            now: now
        )
        XCTAssertEqual(carplayMatches.map(\.slug), ["mymusic"])

        // Search by Chinese category name ("游戏")
        let gameSearch = CatalogEngine.filterAndSort(
            apps: apps,
            query: "游戏",
            filter: .all,
            sort: .name,
            pinnedSlugs: [],
            installStateProvider: { _ in .notInstalled },
            now: now
        )
        XCTAssertTrue(gameSearch.contains(where: { $0.slug == "mygame" }))
        XCTAssertTrue(gameSearch.allSatisfy { $0.resolvedCategory == .game })
    }

    func testPinningSortingAndChipsAtThirtyAppScale() {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let apps = makeThirtyAppDataset(now: now)

        let suiteName = "com.example.store.tests.pins.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let pinStore = PinStore(userDefaults: defaults)
        XCTAssertTrue(pinStore.togglePin("family-app-28"))
        XCTAssertTrue(pinStore.togglePin("mygame"))
        XCTAssertEqual(pinStore.pinnedSlugs, ["family-app-28", "mygame"])

        // Verify persistence reload
        let reloadedPins = PinStore(userDefaults: defaults)
        XCTAssertEqual(reloadedPins.pinnedSlugs, ["family-app-28", "mygame"])

        // Sort: pinnedRecent should put pinned apps first regardless of age
        let sortedPinned = CatalogEngine.filterAndSort(
            apps: apps,
            query: "",
            filter: .all,
            sort: .pinnedRecent,
            pinnedSlugs: reloadedPins.pinnedSlugs,
            installStateProvider: { _ in .notInstalled },
            now: now
        )
        XCTAssertEqual(Set(sortedPinned.prefix(2).map(\.slug)), ["mygame", "family-app-28"])

        // Sort: size should put largest IPA first (mygame is 558MB)
        let sortedSize = CatalogEngine.filterAndSort(
            apps: apps,
            query: "",
            filter: .all,
            sort: .size,
            pinnedSlugs: reloadedPins.pinnedSlugs,
            installStateProvider: { _ in .notInstalled },
            now: now
        )
        XCTAssertEqual(sortedSize.first?.slug, "mygame")

        // Sort: newest should put canary (1h ago) first
        let sortedNewest = CatalogEngine.filterAndSort(
            apps: apps,
            query: "",
            filter: .all,
            sort: .newest,
            pinnedSlugs: reloadedPins.pinnedSlugs,
            installStateProvider: { _ in .notInstalled },
            now: now
        )
        XCTAssertEqual(sortedNewest.first?.slug, "canary")

        // Sort: name should sort deterministically
        let sortedName = CatalogEngine.filterAndSort(
            apps: apps,
            query: "",
            filter: .all,
            sort: .name,
            pinnedSlugs: reloadedPins.pinnedSlugs,
            installStateProvider: { _ in .notInstalled },
            now: now
        )
        XCTAssertEqual(sortedName.count, 30)

        // Filter chips for Owner vs Family
        let ownerChips = CatalogEngine.buildFilterChips(
            apps: apps,
            pinnedSlugs: reloadedPins.pinnedSlugs,
            role: .owner,
            installStateProvider: { _ in .notInstalled },
            now: now
        )
        XCTAssertTrue(ownerChips.contains(where: { $0.filter == .pinned && $0.count == 2 }))
        XCTAssertTrue(ownerChips.contains(where: { $0.filter == .ownerOnly && $0.count > 0 }))

        let familyChips = CatalogEngine.buildFilterChips(
            apps: apps.filter { $0.audience == .family },
            pinnedSlugs: reloadedPins.pinnedSlugs,
            role: .family,
            installStateProvider: { _ in .notInstalled },
            now: now
        )
        XCTAssertFalse(familyChips.contains(where: { $0.filter == .ownerOnly }))

        // Featured spotlight selection prefers featured == true
        let featured = CatalogEngine.pickFeaturedApp(from: apps)
        XCTAssertEqual(featured?.slug, "mygame")
    }

    func testPendingUpdatesBadgeMathAndInstallTracker() {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let apps = makeThirtyAppDataset(now: now)

        let suiteName = "com.example.store.tests.tracker.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let tracker = InstallTracker(userDefaults: defaults)
        tracker.markInstalled(slug: "mygame", buildNumber: 4, version: "1.0", at: now) // server is B5 -> update!
        tracker.markInstalled(slug: "mymusic", buildNumber: 12, version: "2.3.1", at: now) // server is B12 -> up to date!
        tracker.markInstalled(slug: "family-app-10", buildNumber: 8, version: "1.8.0", at: now) // server is B10 -> update!

        // Store itself has build 1 locally, server has build 2 -> auto-detected update!
        let badgeCount = CatalogEngine.pendingUpdatesCount(
            apps: apps,
            trackedBuilds: tracker.trackedBuildsMap(),
            selfBundleId: "com.example.ota.store",
            selfBuildNumber: 1,
            hasExternalSelfUpdate: true // should NOT double count since store is already in catalog!
        )
        XCTAssertEqual(badgeCount, 3)

        // When selfBuildNumber == 2 (up to date) and external self updater still reports update=false
        let badgeCountAfterStoreUpdate = CatalogEngine.pendingUpdatesCount(
            apps: apps,
            trackedBuilds: tracker.trackedBuildsMap(),
            selfBundleId: "com.example.ota.store",
            selfBuildNumber: 2,
            hasExternalSelfUpdate: false
        )
        XCTAssertEqual(badgeCountAfterStoreUpdate, 2)

        // Verify InstallTracker persistence across reload
        let reloaded = InstallTracker(userDefaults: defaults)
        XCTAssertEqual(reloaded.record(for: "mygame")?.buildNumber, 4)
    }

    // MARK: - 2. Cookie Parsing & Magic Token Extraction

    func testCookieParserExtractsSessionAcrossFormats() {
        let url = URL(string: "https://ota.example.com:20000/api/v1/auth/login")!
        let headers1 = [
            "Set-Cookie": "xb_ota_session=tok_abc123_XYZ-99; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=15552000"
        ]
        XCTAssertEqual(CookieParser.extractSessionToken(fromHeaders: headers1, url: url), "tok_abc123_XYZ-99")

        // Case-insensitive header key + multiple cookies in Set-Cookie
        let headers2 = [
            "set-cookie": "theme=dark; Path=/, xb_ota_session=sess_multi_456789; HttpOnly; Path=/"
        ]
        XCTAssertEqual(CookieParser.extractSessionToken(fromHeaders: headers2, url: nil), "sess_multi_456789")

        // Missing cookie returns nil
        let headers3 = ["Set-Cookie": "other_cookie=12345; Path=/"]
        XCTAssertNil(CookieParser.extractSessionToken(fromHeaders: headers3, url: url))
    }

    func testMagicTokenExtractorSupportsAllInviteFormats() {
        let token = "inv_FamilyMagicToken_2026_XYZ"

        // #magic= fragment
        XCTAssertEqual(
            MagicTokenExtractor.extract(from: "https://openota.example.com/#magic=\(token)"),
            token
        )
        // ?magic= query
        XCTAssertEqual(
            MagicTokenExtractor.extract(from: "https://ota.example.com:20000/?magic=\(token)"),
            token
        )
        // Custom URL scheme deep link
        XCTAssertEqual(
            MagicTokenExtractor.extract(from: "xiaobaistore://magic?token=\(token)"),
            token
        )
        // Pasted chat text containing link
        XCTAssertEqual(
            MagicTokenExtractor.extract(from: "家人点这个链接直接登小白商店：https://ota.example.com:20000/#magic=\(token)"),
            token
        )
        // Raw token string
        XCTAssertEqual(
            MagicTokenExtractor.extract(from: "  \(token)  "),
            token
        )
        // Rejects too-short, non-ASCII (e.g. Chinese text), or invalid inputs (DEFECT-STORE-004)
        XCTAssertNil(MagicTokenExtractor.extract(from: "short"))
        XCTAssertNil(MagicTokenExtractor.extract(from: "https://openota.example.com/"))
        XCTAssertNil(MagicTokenExtractor.extract(from: "not a valid token with spaces"))
        XCTAssertNil(MagicTokenExtractor.extract(from: "请输入家庭邀请链接"))
        XCTAssertNil(MagicTokenExtractor.extract(from: "家庭邀请码12345678"))
        XCTAssertNil(MagicTokenExtractor.extract(from: "https://openota.example.com/#magic=请输入家庭邀请链接"))
    }

    // MARK: - 2b. AppSchemeValidator Regression Tests (DEFECT-STORE-001)

    func testAppSchemeValidatorBlocksDangerousSchemesAndAllowsValidCustomSchemes() {
        let blockedSchemes: [String] = [
            "http", "https", "HTTP", "HTTPS://",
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

        for raw in blockedSchemes {
            XCTAssertNil(AppSchemeValidator.validatedLaunchURL(for: raw), "Must block dangerous scheme: \(raw)")
            let app = PortalApp(slug: "bad", displayName: "Bad", bundleId: "com.example.bad", urlScheme: raw)
            XCTAssertNil(app.launchURL, "PortalApp.launchURL must block: \(raw)")
        }

        // Reject malformed, leading-colon, embedded-path, too-short, too-long, or non-ASCII schemes
        let malformedSchemes: [String] = [
            "", "   ", "a",
            "://mygame", ":mygame", "mygame://evil.com/path", "mygame/path", "mygame:sub",
            "1mygame", "示例游戏", "cat_dig",
            String(repeating: "a", count: 33),
        ]
        for raw in malformedSchemes {
            XCTAssertNil(AppSchemeValidator.validatedLaunchURL(for: raw), "Must reject malformed scheme: \(raw)")
        }

        // Valid custom app schemes (normalized to lowercase <scheme>://)
        XCTAssertEqual(AppSchemeValidator.validatedLaunchURL(for: "xiaobaistore")?.absoluteString, "xiaobaistore://")
        XCTAssertEqual(AppSchemeValidator.validatedLaunchURL(for: "MyGame://")?.absoluteString, "mygame://")
        XCTAssertEqual(AppSchemeValidator.validatedLaunchURL(for: "  my.app-v2+ota:  ")?.absoluteString, "my.app-v2+ota://")
        let validApp = PortalApp(slug: "mygame", displayName: "示例游戏", bundleId: "com.example.mygame", urlScheme: "mygame")
        XCTAssertEqual(validApp.launchURL?.absoluteString, "mygame://")
    }

    // MARK: - 2c. IconURLValidator Regression Tests (DEFECT-STORE-002)

    func testIconURLValidatorEnforcesTrustedOriginsAndIconPath() {
        let validIconURLs = [
            "https://ota.example.com/ota/icon/mygame/rel_20261202_b0005/512.png?exp=1800000000&sig=abcdef1234",
            "https://ota-t.example.com/ota/icon/mygame/rel_20261202_b0005/512.png?exp=1800000000&sig=abcdef1234",
            "https://ota.example.com:20000/ota/icon/mygame/rel_20261202_b0005/512.png?exp=1800000000&sig=abcdef1234",
            "https://openota.example.com/ota/icon/mygame/rel_20261202_b0005/57.png?exp=1800000000&sig=abcdef1234",
        ]
        for raw in validIconURLs {
            XCTAssertTrue(IconURLValidator.isValid(URL(string: raw)), "Should accept valid icon URL: \(raw)")
        }

        let blockedIconURLs = [
            // Untrusted hosts & wrong port
            "https://evil.com/ota/icon/mygame/rel_1/512.png",
            "https://openota.example.com.evil.com/ota/icon/mygame/rel_1/512.png",
            "https://ota.example.com:20001/ota/icon/mygame/rel_1/512.png",
            // HTTP downgrade
            "http://openota.example.com/ota/icon/mygame/rel_1/512.png",
            // Userinfo spoofing
            "https://openota.example.com@evil.com/ota/icon/mygame/rel_1/512.png",
            "https://user:pass@openota.example.com/ota/icon/mygame/rel_1/512.png",
            // Fragment smuggling
            "https://openota.example.com/ota/icon/mygame/rel_1/512.png#frag",
            // Non-/ota/icon/ paths
            "https://openota.example.com/api/v1/portal/apps",
            "https://openota.example.com/ota/icon/",
            "https://openota.example.com/ota/dl/mygame/rel_1/abc.ipa",
            // Path traversal (raw and percent-encoded)
            "https://openota.example.com/ota/icon/../dl/mygame/rel_1/abc.ipa",
            "https://openota.example.com/ota/icon/%2e%2e/dl/mygame/rel_1/abc.ipa",
            "https://openota.example.com/ota/icon/%2E%2E/secret.png",
            "https://openota.example.com/ota/icon/mygame/./512.png",
            // Backslash authority differential
            "https://openota.example.com\\@evil.com/ota/icon/mygame/512.png",
        ]
        for raw in blockedIconURLs {
            XCTAssertFalse(IconURLValidator.isValid(URL(string: raw)), "Must reject untrusted icon URL: \(raw)")
        }
        XCTAssertFalse(IconURLValidator.isValid(nil))
    }

    // MARK: - 3. Strict itms-services:// Install URL Validator

    func testStrictInstallURLValidatorAcceptsAllFourTrustedOriginsAndRejectsAttacks() {
        let validManifests = [
            "https://ota.example.com/ota/m/mygame/rel_01.plist?exp=1800000000&sig=deadbeef",
            "https://ota-t.example.com/ota/m/mygame/rel_01.plist?exp=1800000000&sig=deadbeef",
            "https://ota.example.com:20000/ota/m/mygame/rel_01.plist?exp=1800000000&sig=deadbeef",
            "https://openota.example.com/ota/m/mygame/rel_01.plist?exp=1800000000&sig=deadbeef",
        ]

        let allowedChars = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-._~"))
        for manifest in validManifests {
            let encoded = manifest.addingPercentEncoding(withAllowedCharacters: allowedChars)!
            let url = URL(string: "itms-services://?action=download-manifest&url=\(encoded)")!
            XCTAssertTrue(InstallURLValidator.isValid(url), "Should accept \(manifest)")
        }

        // Reject attacks
        let badURLs: [String] = [
            // Evil host
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fevil.com%2Fm.plist",
            // Lookalike subdomain suffix
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com.evil.com%2Fm.plist",
            // Wrong port
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fota.example.com%3A20001%2Fm.plist",
            // HTTP downgrade
            "itms-services://?action=download-manifest&url=http%3A%2F%2Fopenota.example.com%2Fm.plist",
            // Unencoded & truncation
            "itms-services://?action=download-manifest&url=https://openota.example.com/ota/m/a/b.plist?exp=1&sig=2",
            // HPP duplicate url param
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist&url=https%3A%2F%2Fevil.com%2Fm.plist",
            // Outer host present
            "itms-services://evil.com/?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist",
            // Outer fragment present
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist#frag",
            // Inner userinfo spoofing
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%40evil.com%2Fm.plist",
            // Inner fragment smuggling
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist%23evil",
            // Path traversal
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fota%2F..%2Fsecret.plist",
            // Wrong scheme
            "https://openota.example.com/?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist",
        ]

        for raw in badURLs {
            let url = URL(string: raw)
            XCTAssertFalse(InstallURLValidator.isValid(url), "Must reject malicious URL: \(raw)")
        }
    }

    // MARK: - 4. Multi-Channel Selection & Failover Tests

    func testChannelSelectorPoliciesAndLatency() {
        // When at home (LAN + IPv6 + FRP reachable), .auto picks LAN
        let homeProbes = [
            ChannelProbeResult(channel: .lan, reachable: true, latencyMs: 8),
            ChannelProbeResult(channel: .tailscale, reachable: true, latencyMs: 22),
            ChannelProbeResult(channel: .ipv6, reachable: true, latencyMs: 30),
            ChannelProbeResult(channel: .frp, reachable: true, latencyMs: 45),
        ]
        XCTAssertEqual(ChannelSelector.selectBestChannel(from: homeProbes, policy: .auto)?.channel, .lan)
        XCTAssertEqual(ChannelSelector.selectBestChannel(from: homeProbes, policy: .preferIPv6)?.channel, .ipv6)
        XCTAssertEqual(ChannelSelector.selectBestChannel(from: homeProbes, policy: .preferFRP)?.channel, .frp)

        // When outside on 5G (LAN/TS unreachable, IPv6 55ms, FRP 40ms -> within 80ms -> .auto prefers IPv6 direct)
        let cellularProbes = [
            ChannelProbeResult(channel: .lan, reachable: false, latencyMs: nil),
            ChannelProbeResult(channel: .tailscale, reachable: false, latencyMs: nil),
            ChannelProbeResult(channel: .ipv6, reachable: true, latencyMs: 55),
            ChannelProbeResult(channel: .frp, reachable: true, latencyMs: 40),
        ]
        XCTAssertEqual(ChannelSelector.selectBestChannel(from: cellularProbes, policy: .auto)?.channel, .ipv6)

        // When outside on pure IPv4 Wi-Fi (only FRP reachable), even .preferIPv6 falls back to FRP
        let ipv4OnlyProbes = [
            ChannelProbeResult(channel: .lan, reachable: false, latencyMs: nil),
            ChannelProbeResult(channel: .tailscale, reachable: false, latencyMs: nil),
            ChannelProbeResult(channel: .ipv6, reachable: false, latencyMs: nil),
            ChannelProbeResult(channel: .frp, reachable: true, latencyMs: 48),
        ]
        XCTAssertEqual(ChannelSelector.selectBestChannel(from: ipv4OnlyProbes, policy: .preferIPv6)?.channel, .frp)
    }

    func testAPIClientFailoverCookiePropagationAnd401Handling() async throws {
        MockURLProtocol.reset()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        let mockSession = URLSession(configuration: config)

        let client = StoreAPIClient(policy: .auto, requestTimeout: 3.0, probeTimeout: 1.0, urlSession: mockSession)

        // Scenario A: LAN returns timeout error, Tailscale returns 502, IPv6 returns 200 with Set-Cookie!
        MockURLProtocol.setHandler { request in
            let url = request.url!
            let host = url.host ?? ""
            let port = url.port

            if host == "ota.example.com" && port == nil {
                throw URLError(.timedOut)
            }
            if host == "ota-t.example.com" {
                let resp = HTTPURLResponse(url: url, statusCode: 502, httpVersion: nil, headerFields: nil)!
                return (resp, Data("Bad Gateway".utf8))
            }
            if host == "ota.example.com" && port == 20000 {
                if url.path == "/api/v1/auth/login" {
                    let resp = HTTPURLResponse(
                        url: url,
                        statusCode: 200,
                        httpVersion: nil,
                        headerFields: [
                            "Content-Type": "application/json",
                            "Set-Cookie": "xb_ota_session=cross_channel_tok_777; Path=/; HttpOnly; Secure"
                        ]
                    )!
                    return (resp, Data(#"{"role":"owner","member_name":"主人"}"#.utf8))
                }
                if url.path == "/api/v1/portal/apps" {
                    // Fail IPv6 with 403 -> must fail over to FRP and carry the exact same Cookie!
                    let resp = HTTPURLResponse(url: url, statusCode: 403, httpVersion: nil, headerFields: nil)!
                    return (resp, Data("Forbidden".utf8))
                }
            }
            if host == "openota.example.com" && url.path == "/api/v1/portal/apps" {
                let cookie = request.value(forHTTPHeaderField: "Cookie")
                XCTAssertEqual(cookie, "xb_ota_session=cross_channel_tok_777")
                let resp = HTTPURLResponse(
                    url: url,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: ["Content-Type": "application/json"]
                )!
                let payload = #"{"role":"owner","member_name":"主人","origin":"https://openota.example.com","apps":[]}"#
                return (resp, Data(payload.utf8))
            }
            throw URLError(.cannotConnectToHost)
        }

        let loginResult = try await client.loginWithPIN("123456")
        XCTAssertEqual(loginResult.sessionToken, "cross_channel_tok_777")
        XCTAssertEqual(loginResult.channel, .ipv6)
        XCTAssertEqual(loginResult.sessionInfo.role, .owner)

        // Now fetch apps: IPv6 fails with 403 -> client transparently fails over to FRP carrying the same Cookie!
        let appsEnvelope = try await client.fetchPortalApps(sessionToken: loginResult.sessionToken)
        XCTAssertEqual(appsEnvelope.channel, .frp)
        XCTAssertEqual(appsEnvelope.value.role, .owner)

        // Scenario B: 401 must immediately throw .unauthorized WITHOUT failing over to other channels
        let visitedHosts = LockedBox<[String]>([])
        MockURLProtocol.setHandler { request in
            let url = request.url!
            visitedHosts.mutate { $0.append(url.host ?? "") }
            let resp = HTTPURLResponse(url: url, statusCode: 401, httpVersion: nil, headerFields: nil)!
            return (resp, Data(#"{"detail":"Unauthorized"}"#.utf8))
        }

        do {
            _ = try await client.fetchPortalApps(sessionToken: "expired_tok")
            XCTFail("Expected unauthorized error")
        } catch let err as StoreAPIError {
            if case .unauthorized = err {
                XCTAssertEqual(visitedHosts.value.count, 1, "401 must stop immediately without failing over")
            } else {
                XCTFail("Unexpected StoreAPIError: \(err)")
            }
        }

        // Scenario C: Owner rollback returns friendly LAN-only error when internal channels return 403/unreachable
        MockURLProtocol.setHandler { request in
            let url = request.url!
            let resp = HTTPURLResponse(url: url, statusCode: 403, httpVersion: nil, headerFields: nil)!
            return (resp, Data(#"{"detail":"Forbidden"}"#.utf8))
        }
        do {
            _ = try await client.rollbackApp(slug: "mygame", releaseId: "rel_1", adminToken: "dummy-token")
            XCTFail("Expected adminLanOnly error")
        } catch let err as StoreAPIError {
            XCTAssertEqual(err, .adminLanOnly)
            XCTAssertEqual(err.localizedChineseMessage, "回滚操作仅限家庭内网或 Tailscale 使用")
        }
    }

    // MARK: - 5. Health Summary Parsing

    func testHealthReportNormalizerParsesDoctorPayload() throws {
        let json = #"""
        {
          "id": 7,
          "reporter": "mac-watchdog:your-mac",
          "status": "warning",
          "created_at": "2026-12-02T14:00:00Z",
          "details": {
            "summary": "证书正常；TLS 正常 4/4；服务探针 4/4 正常",
            "certificates": {
              "items": [
                {
                  "name": "Apple Development: Your Name",
                  "days_remaining": 280,
                  "not_after": "2027-06-30T00:00:00Z",
                  "status": "ok"
                }
              ]
            },
            "profiles": {
              "items": [
                {
                  "name": "iOS Team Provisioning Profile: com.example.mygame",
                  "days_remaining": 24,
                  "status": "warning",
                  "is_ios_ota_relevant": true,
                  "missing_family_udids": []
                }
              ]
            },
            "tls": {
              "items": [
                {
                  "label": "外网通用 FRP",
                  "target": "openota.example.com:443",
                  "days_remaining": 62,
                  "issuer": "Let's Encrypt",
                  "status": "ok"
                }
              ]
            },
            "services": {
              "items": [
                {
                  "label": "5G IPv6 直连",
                  "status": "ok",
                  "latency_ms": 28
                }
              ]
            }
          }
        }
        """#
        let health = try JSONDecoder().decode(HealthSummary.self, from: Data(json.utf8))
        let report = health.normalized()
        XCTAssertEqual(report.overallSeverity, .warning)
        XCTAssertEqual(report.rows.count, 4)
        XCTAssertEqual(report.rows[0].group, "签名证书")
        XCTAssertEqual(report.rows[0].daysRemaining, 280)
        XCTAssertEqual(report.rows[1].severity, .warning)
        XCTAssertEqual(report.rows[2].group, "通道 TLS")
        XCTAssertEqual(report.rows[3].group, "服务探针")
    }

    // MARK: - 6. Session Credential Hygiene Regression Tests (DEFECT-STORE-003)

    func testSessionCredentialManagerWipesAdminTokenOnLogoutAndFamilySwitch() {
        let store = InMemorySecretStore()
        let manager = SessionCredentialManager(store: store)

        // 1. Owner logs in & configures LAN admin token
        manager.applyLogin(sessionToken: "owner_sess_12345678", role: .owner)
        XCTAssertTrue(manager.saveOwnerAdminToken("owner_admin_secret_xyz"))
        XCTAssertEqual(manager.readSessionToken(), "owner_sess_12345678")
        XCTAssertEqual(manager.readOwnerAdminToken(), "owner_admin_secret_xyz")
        XCTAssertTrue(manager.hasOwnerAdminToken())

        // 2. Switching to family role immediately wipes ownerAdminToken while updating sessionToken
        manager.applyLogin(sessionToken: "family_sess_87654321", role: .family)
        XCTAssertEqual(manager.readSessionToken(), "family_sess_87654321")
        XCTAssertNil(manager.readOwnerAdminToken(), "Switching to family must wipe ownerAdminToken")
        XCTAssertFalse(manager.hasOwnerAdminToken())

        // 3. Owner logs back in, configures admin token, then logs out -> BOTH tokens must be wiped
        manager.applyLogin(sessionToken: "owner_sess_99999999", role: .owner)
        XCTAssertTrue(manager.saveOwnerAdminToken("owner_admin_secret_2"))
        XCTAssertTrue(manager.hasOwnerAdminToken())

        manager.clearAllOnLogout()
        XCTAssertNil(manager.readSessionToken(), "Logout must wipe sessionToken")
        XCTAssertNil(manager.readOwnerAdminToken(), "Logout must wipe ownerAdminToken")
        XCTAssertFalse(manager.hasOwnerAdminToken())
    }
}

private final class InMemorySecretStore: SecureSecretStoring, @unchecked Sendable {
    private let lock = NSLock()
    private var values: [String: String] = [:]

    func readSecret(account: String) -> String? {
        lock.lock()
        defer { lock.unlock() }
        return values[account]
    }

    @discardableResult
    func saveSecret(_ value: String, account: String) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        values[account] = value
        return true
    }

    @discardableResult
    func deleteSecret(account: String) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        values.removeValue(forKey: account)
        return true
    }
}

// MARK: - Thread-Safe Helpers

private final class LockedBox<T>: @unchecked Sendable {
    private let lock = NSLock()
    private var storage: T

    init(_ initial: T) {
        self.storage = initial
    }

    var value: T {
        lock.lock()
        defer { lock.unlock() }
        return storage
    }

    func mutate(_ block: (inout T) -> Void) {
        lock.lock()
        defer { lock.unlock() }
        block(&storage)
    }
}

private final class MockURLProtocol: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    private static nonisolated(unsafe) var handler: (@Sendable (URLRequest) throws -> (HTTPURLResponse, Data))?

    static func reset() {
        lock.lock()
        handler = nil
        lock.unlock()
    }

    static func setHandler(_ newHandler: @escaping @Sendable (URLRequest) throws -> (HTTPURLResponse, Data)) {
        lock.lock()
        handler = newHandler
        lock.unlock()
    }

    override class func canInit(with request: URLRequest) -> Bool {
        true
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest {
        request
    }

    override func startLoading() {
        Self.lock.lock()
        let currentHandler = Self.handler
        Self.lock.unlock()

        guard let currentHandler else {
            client?.urlProtocol(self, didFailWithError: URLError(.unknown))
            return
        }
        do {
            let (response, data) = try currentHandler(request)
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}
