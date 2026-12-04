import Foundation
import XCTest
@testable import FamilyOTAUpdater

@MainActor
final class FamilyOTAUpdaterTests: XCTestCase {
    private var activeTestIDs: [String] = []
    private var activeSuiteNames: [String] = []

    override func tearDown() async throws {
        for id in activeTestIDs {
            MockURLProtocol.unregister(testID: id)
        }
        activeTestIDs.removeAll()
        for suite in activeSuiteNames {
            UserDefaults().removePersistentDomain(forName: suite)
        }
        activeSuiteNames.removeAll()
        try await super.tearDown()
    }

    // MARK: - Helpers

    private func makeDefaults() -> UserDefaults {
        let suite = "com.example.familyota.tests.\(UUID().uuidString)"
        activeSuiteNames.append(suite)
        let defaults = UserDefaults(suiteName: suite)!
        defaults.removePersistentDomain(forName: suite)
        return defaults
    }

    private func makeSession(handler: @escaping MockURLProtocol.Handler) -> URLSession {
        let testID = UUID().uuidString
        activeTestIDs.append(testID)
        MockURLProtocol.register(testID: testID, handler: handler)
        return MockURLProtocol.makeSession(testID: testID)
    }

    private nonisolated static func makeCheckJSON(
        slug: String = "mygame",
        displayName: String = "示例游戏",
        bundleId: String = "com.example.mygame",
        currentBuild: Int = 4,
        latestVersion: String = "1.0",
        latestBuild: Int = 5,
        updateAvailable: Bool = true,
        forceUpdate: Bool = false,
        releaseId: String? = "rel_20261202_b0005_a1b2c3d4",
        releaseNotes: String = "新增小猫互动与性能优化",
        ipaSizeBytes: Int64 = 18_500_000,
        manifestURL: String? = "https://openota.example.com/ota/m/mygame/rel_20261202_b0005_a1b2c3d4.plist?exp=1999999999&sig=deadbeef",
        installURL: String? = "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fota%2Fm%2Fmygame%2Frel_20261202_b0005_a1b2c3d4.plist%3Fexp%3D1999999999%26sig%3Ddeadbeef"
    ) -> Data {
        var payload: [String: Any] = [
            "slug": slug,
            "display_name": displayName,
            "bundle_id": bundleId,
            "current_build": currentBuild,
            "latest_version": latestVersion,
            "latest_build": latestBuild,
            "update_available": updateAvailable,
            "force_update": forceUpdate,
            "release_notes": releaseNotes,
            "ipa_size_bytes": ipaSizeBytes,
            "published_at": "2026-12-02T07:00:00Z",
            "expires_at": "2026-12-02T07:15:00Z",
        ]
        if let releaseId { payload["release_id"] = releaseId }
        if let manifestURL { payload["manifest_url"] = manifestURL }
        if let installURL { payload["install_url"] = installURL }
        return try! JSONSerialization.data(withJSONObject: payload, options: [])
    }

    private nonisolated static func httpResponse(url: URL, statusCode: Int = 200) -> HTTPURLResponse {
        HTTPURLResponse(
            url: url,
            statusCode: statusCode,
            httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "application/json"]
        )!
    }

    // MARK: - 1. Update Available

    func testUpdateAvailableDecodesAllFieldsAndSendsExpectedRequest() async {
        let recordedRequests = LockedState<[URLRequest]>([])
        let payload = Self.makeCheckJSON(currentBuild: 4, latestVersion: "1.0", latestBuild: 5)

        let session = makeSession { request in
            recordedRequests.withLock { $0.append(request) }
            return (Self.httpResponse(url: request.url!), payload)
        }

        let config = OTAUpdateConfiguration(
            appSlug: "mygame",
            clientToken: "tok-mygame-readonly",
            channel: "stable"
        )
        let updater = FamilyOTAUpdater(
            config: config,
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: makeDefaults()
        )

        let result = await updater.checkIfNeeded()

        XCTAssertNotNil(result)
        XCTAssertEqual(updater.availableUpdate, result)
        XCTAssertFalse(updater.isChecking)
        XCTAssertEqual(result?.slug, "mygame")
        XCTAssertEqual(result?.displayName, "示例游戏")
        XCTAssertEqual(result?.bundleId, "com.example.mygame")
        XCTAssertEqual(result?.latestVersion, "1.0")
        XCTAssertEqual(result?.latestBuild, 5)
        XCTAssertEqual(result?.updateAvailable, true)
        XCTAssertEqual(result?.forceUpdate, false)
        XCTAssertEqual(result?.ipaSizeBytes, 18_500_000)
        XCTAssertEqual(result?.installURL?.scheme, "itms-services")

        let requests = recordedRequests.current
        XCTAssertEqual(requests.count, 1)
        let req = requests[0]
        XCTAssertEqual(req.httpMethod, "GET")
        XCTAssertEqual(req.value(forHTTPHeaderField: "X-App-Token"), "tok-mygame-readonly")
        let comps = URLComponents(url: req.url!, resolvingAgainstBaseURL: false)
        XCTAssertEqual(comps?.host, "openota.example.com")
        XCTAssertEqual(comps?.path, "/api/v1/apps/mygame/check")
        let query = Dictionary(uniqueKeysWithValues: (comps?.queryItems ?? []).map { ($0.name, $0.value ?? "") })
        XCTAssertEqual(query["build"], "4")
        XCTAssertEqual(query["version"], "1.0")
        XCTAssertEqual(query["channel"], "stable")
    }

    // MARK: - 2. Already Up-To-Date & Build Regression Guard

    func testAlreadyUpToDateReturnsNil() async {
        let payload = Self.makeCheckJSON(
            currentBuild: 5,
            latestBuild: 5,
            updateAvailable: false,
            installURL: nil
        )
        let session = makeSession { request in
            (Self.httpResponse(url: request.url!), payload)
        }
        let updater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
            currentBuild: 5,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: makeDefaults()
        )

        let result = await updater.checkIfNeeded()
        XCTAssertNil(result)
        XCTAssertNil(updater.availableUpdate)
    }

    func testBuildRegressionGuardRejectsEqualOrLowerBuildEvenWhenUpdateAvailableTrue() async {
        for serverBuild in [5, 4, 1] {
            let payload = Self.makeCheckJSON(
                currentBuild: 5,
                latestBuild: serverBuild,
                updateAvailable: true // Server mistakenly claims an update is available
            )
            let session = makeSession { request in
                (Self.httpResponse(url: request.url!), payload)
            }
            let updater = FamilyOTAUpdater(
                config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
                currentBuild: 5,
                currentVersion: "1.0",
                urlSession: session,
                userDefaults: makeDefaults()
            )

            let result = await updater.checkIfNeeded()
            XCTAssertNil(result, "Expected regression guard to reject latestBuild=\(serverBuild) when currentBuild=5")
            XCTAssertNil(updater.availableUpdate)
        }
    }

    // MARK: - 3. Dual-Endpoint Failover

    func testDualEndpointFailoverOnHTTP500() async {
        let visitedHosts = LockedState<[String]>([])
        let payload = Self.makeCheckJSON(
            currentBuild: 4,
            latestBuild: 6,
            installURL: "itms-services://?action=download-manifest&url=https%3A%2F%2Fota.example.com%3A20000%2Fota%2Fm%2Fmygame%2Frel_6.plist%3Fexp%3D1999999999%26sig%3Dabcd"
        )

        let session = makeSession { request in
            let hostPort = "\(request.url!.host!):\(request.url!.port ?? 443)"
            visitedHosts.withLock { $0.append(hostPort) }
            if request.url!.host == "openota.example.com" {
                return (Self.httpResponse(url: request.url!, statusCode: 502), Data("Bad Gateway".utf8))
            }
            return (Self.httpResponse(url: request.url!, statusCode: 200), payload)
        }

        let updater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: makeDefaults()
        )

        let result = await updater.checkIfNeeded()
        XCTAssertNotNil(result)
        XCTAssertEqual(result?.latestBuild, 6)
        XCTAssertEqual(visitedHosts.current, ["openota.example.com:443", "ota.example.com:20000"])
    }

    func testDualEndpointFailoverOnNetworkOrTLSError() async {
        let visitedHosts = LockedState<[String]>([])
        let payload = Self.makeCheckJSON(currentBuild: 4, latestBuild: 7)

        let session = makeSession { request in
            visitedHosts.withLock { $0.append(request.url!.host!) }
            if request.url!.host == "openota.example.com" {
                throw URLError(.serverCertificateUntrusted)
            }
            return (Self.httpResponse(url: request.url!, statusCode: 200), payload)
        }

        let updater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: makeDefaults()
        )

        let result = await updater.checkIfNeeded()
        XCTAssertEqual(result?.latestBuild, 7)
        XCTAssertEqual(visitedHosts.current, ["openota.example.com", "ota.example.com"])
    }

    func testDualEndpointFailoverOnCaptivePortalHTML() async {
        let visitedHosts = LockedState<[String]>([])
        let payload = Self.makeCheckJSON(currentBuild: 4, latestBuild: 8)

        let session = makeSession { request in
            visitedHosts.withLock { $0.append(request.url!.host!) }
            if request.url!.host == "openota.example.com" {
                return (Self.httpResponse(url: request.url!, statusCode: 200), Data("<html>Wi-Fi Login</html>".utf8))
            }
            return (Self.httpResponse(url: request.url!, statusCode: 200), payload)
        }

        let updater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: makeDefaults()
        )

        let result = await updater.checkIfNeeded()
        XCTAssertEqual(result?.latestBuild, 8)
        XCTAssertEqual(visitedHosts.current, ["openota.example.com", "ota.example.com"])
    }

    func testDualEndpointFailoverOnHTTP403And404() async {
        for primaryStatus in [403, 404] {
            let visitedHosts = LockedState<[String]>([])
            let payload = Self.makeCheckJSON(
                currentBuild: 4,
                latestBuild: 9,
                installURL: "itms-services://?action=download-manifest&url=https%3A%2F%2Fota.example.com%3A20000%2Fota%2Fm%2Fmygame%2Frel_9.plist%3Fexp%3D1999999999%26sig%3Dabcd"
            )

            let session = makeSession { request in
                visitedHosts.withLock { $0.append(request.url!.host!) }
                if request.url!.host == "openota.example.com" {
                    return (Self.httpResponse(url: request.url!, statusCode: primaryStatus), Data("Proxy Error".utf8))
                }
                return (Self.httpResponse(url: request.url!, statusCode: 200), payload)
            }

            let updater = FamilyOTAUpdater(
                config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
                currentBuild: 4,
                currentVersion: "1.0",
                urlSession: session,
                userDefaults: makeDefaults()
            )

            let result = await updater.checkIfNeeded()
            XCTAssertEqual(result?.latestBuild, 9, "Expected HTTP \(primaryStatus) on primary to fail over to secondary")
            XCTAssertEqual(visitedHosts.current, ["openota.example.com", "ota.example.com"])
        }
    }

    func testAllEndpoints403Or404DoesNotStampThrottle() async {
        let defaults = makeDefaults()
        let shouldFailAll = LockedState<Bool>(true)
        let callCount = LockedState<Int>(0)
        let now = Date(timeIntervalSince1970: 1_700_000_000)
        let payload = Self.makeCheckJSON(currentBuild: 4, latestBuild: 10)

        let session = makeSession { request in
            callCount.withLock { $0 += 1 }
            if shouldFailAll.current {
                let code = request.url!.host == "openota.example.com" ? 403 : 404
                return (Self.httpResponse(url: request.url!, statusCode: code), Data())
            }
            return (Self.httpResponse(url: request.url!, statusCode: 200), payload)
        }

        let updater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok", minimumCheckInterval: 1800),
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: defaults,
            now: { now }
        )

        // First attempt: primary=403, secondary=404 -> returns nil silently, NO throttle stamped
        let first = await updater.checkIfNeeded()
        XCTAssertNil(first)
        XCTAssertEqual(callCount.current, 2)

        // Endpoints recover immediately -> non-forced checkIfNeeded() must NOT be throttled
        shouldFailAll.withLock { $0 = false }
        let second = await updater.checkIfNeeded(force: false)
        XCTAssertEqual(second?.latestBuild, 10)
        XCTAssertEqual(callCount.current, 3)
    }

    // MARK: - 4. Silent Failure (Offline / Timeout / 401 / Malformed JSON / Misconfigured)

    func testSilentFailureWhenOfflineOrTimedOut() async {
        for errorCode in [URLError.notConnectedToInternet, URLError.timedOut] {
            let session = makeSession { _ in
                throw URLError(errorCode)
            }
            let updater = FamilyOTAUpdater(
                config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
                currentBuild: 4,
                currentVersion: "1.0",
                urlSession: session,
                userDefaults: makeDefaults()
            )

            let result = await updater.checkIfNeeded()
            XCTAssertNil(result)
            XCTAssertNil(updater.availableUpdate)
            XCTAssertFalse(updater.isChecking)
        }
    }

    func testSilentFailureOnHTTP401StopsWithoutFailover() async {
        let callCount = LockedState<Int>(0)
        let session = makeSession { request in
            callCount.withLock { $0 += 1 }
            return (Self.httpResponse(url: request.url!, statusCode: 401), Data("{\"detail\":\"unauthorized\"}".utf8))
        }

        let updater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "bad-token"),
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: makeDefaults()
        )

        let result = await updater.checkIfNeeded()
        XCTAssertNil(result)
        XCTAssertNil(updater.availableUpdate)
        XCTAssertEqual(callCount.current, 1, "401 auth rejection should stop immediately instead of hammering fallback")
    }

    func testSilentFailureOnMalformedJSON() async {
        let session = makeSession { request in
            (Self.httpResponse(url: request.url!, statusCode: 200), Data("{not-valid-json".utf8))
        }

        let updater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: makeDefaults()
        )

        let result = await updater.checkIfNeeded()
        XCTAssertNil(result)
        XCTAssertNil(updater.availableUpdate)
    }

    func testSilentFailureWhenMisconfiguredMakesZeroNetworkCalls() async {
        let callCount = LockedState<Int>(0)
        let session = makeSession { request in
            callCount.withLock { $0 += 1 }
            return (Self.httpResponse(url: request.url!), Self.makeCheckJSON())
        }

        let badConfigs = [
            OTAUpdateConfiguration(appSlug: "", clientToken: "tok"),
            OTAUpdateConfiguration(appSlug: "../admin", clientToken: "tok"),
            OTAUpdateConfiguration(appSlug: "mygame", clientToken: "   "),
            OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok", endpoints: []),
        ]

        for badConfig in badConfigs {
            let updater = FamilyOTAUpdater(
                config: badConfig,
                currentBuild: 4,
                currentVersion: "1.0",
                urlSession: session,
                userDefaults: makeDefaults()
            )
            let result = await updater.checkIfNeeded(force: true)
            XCTAssertNil(result)
        }
        XCTAssertEqual(callCount.current, 0)
    }

    // MARK: - 5. Throttling & Force Override

    func testThrottlingSkipsNetworkWithinIntervalPersistsAcrossInstancesAndForceOverrides() async {
        let defaults = makeDefaults()
        let callCount = LockedState<Int>(0)
        let clock = LockedState<Date>(Date(timeIntervalSince1970: 1_700_000_000))
        let payload = Self.makeCheckJSON(currentBuild: 4, latestBuild: 5)

        let session = makeSession { request in
            callCount.withLock { $0 += 1 }
            return (Self.httpResponse(url: request.url!), payload)
        }

        let config = OTAUpdateConfiguration(
            appSlug: "mygame",
            clientToken: "tok",
            minimumCheckInterval: 1800
        )

        let updater1 = FamilyOTAUpdater(
            config: config,
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: defaults,
            now: { clock.current }
        )

        // 1st check hits network
        let first = await updater1.checkIfNeeded()
        XCTAssertEqual(first?.latestBuild, 5)
        XCTAssertEqual(callCount.current, 1)

        // 2nd check 60s later is throttled (no network call)
        clock.withLock { $0 = $0.addingTimeInterval(60) }
        let second = await updater1.checkIfNeeded()
        XCTAssertEqual(second?.latestBuild, 5)
        XCTAssertEqual(callCount.current, 1)

        // New instance using same UserDefaults also respects persisted throttle
        let updater2 = FamilyOTAUpdater(
            config: config,
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: defaults,
            now: { clock.current }
        )
        let throttledFresh = await updater2.checkIfNeeded()
        XCTAssertNil(throttledFresh)
        XCTAssertEqual(callCount.current, 1)

        // force: true bypasses throttle
        let forced = await updater2.checkIfNeeded(force: true)
        XCTAssertEqual(forced?.latestBuild, 5)
        XCTAssertEqual(callCount.current, 2)

        // Advancing clock past minimumCheckInterval triggers network again
        clock.withLock { $0 = $0.addingTimeInterval(1801) }
        let expired = await updater2.checkIfNeeded()
        XCTAssertEqual(expired?.latestBuild, 5)
        XCTAssertEqual(callCount.current, 3)
    }

    func testThrottlingIsNamespacedPerAppSlug() async {
        let defaults = makeDefaults()
        let callCount = LockedState<Int>(0)
        let now = Date(timeIntervalSince1970: 1_700_000_000)

        let session = makeSession { request in
            callCount.withLock { $0 += 1 }
            let slug = request.url!.path.contains("/canary/") ? "canary" : "mygame"
            return (Self.httpResponse(url: request.url!), Self.makeCheckJSON(slug: slug, currentBuild: 1, latestBuild: 2))
        }

        let mygameUpdater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok1", minimumCheckInterval: 1800),
            currentBuild: 1,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: defaults,
            now: { now }
        )
        let canaryUpdater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "canary", clientToken: "tok2", minimumCheckInterval: 1800),
            currentBuild: 1,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: defaults,
            now: { now }
        )

        _ = await mygameUpdater.checkIfNeeded()
        _ = await canaryUpdater.checkIfNeeded()
        XCTAssertEqual(callCount.current, 2)
    }

    // MARK: - 6. Dismiss Memory & Force Update Override

    func testDismissHidesSameBuildReTriggersOnNewerBuildAndForceUpdateIgnoresDismiss() async {
        let defaults = makeDefaults()
        let serverState = LockedState<(build: Int, force: Bool)>((5, false))

        let session = makeSession { request in
            let current = serverState.current
            let payload = Self.makeCheckJSON(
                currentBuild: 4,
                latestBuild: current.build,
                updateAvailable: true,
                forceUpdate: current.force
            )
            return (Self.httpResponse(url: request.url!), payload)
        }

        let config = OTAUpdateConfiguration(
            appSlug: "mygame",
            clientToken: "tok",
            minimumCheckInterval: 0
        )
        let updater = FamilyOTAUpdater(
            config: config,
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: defaults
        )

        // Build 5 arrives -> shown
        let build5 = await updater.checkIfNeeded()
        XCTAssertEqual(build5?.latestBuild, 5)
        XCTAssertNotNil(updater.availableUpdate)

        // User taps "稍后再说"
        updater.dismiss(build5!)
        XCTAssertNil(updater.availableUpdate)

        // Subsequent check (even force: true & across new instance) keeps build 5 hidden
        let relaunchedUpdater = FamilyOTAUpdater(
            config: config,
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: session,
            userDefaults: defaults
        )
        let suppressed = await relaunchedUpdater.checkIfNeeded(force: true)
        XCTAssertNil(suppressed)
        XCTAssertNil(relaunchedUpdater.availableUpdate)

        // Server flips force_update = true for build 5 -> bypasses dismiss!
        serverState.withLock { $0 = (5, true) }
        let forcedBuild5 = await relaunchedUpdater.checkIfNeeded(force: true)
        XCTAssertEqual(forcedBuild5?.latestBuild, 5)
        XCTAssertEqual(forcedBuild5?.forceUpdate, true)

        // Server releases build 6 (non-forced) -> newer build re-triggers!
        serverState.withLock { $0 = (6, false) }
        let build6 = await relaunchedUpdater.checkIfNeeded(force: true)
        XCTAssertEqual(build6?.latestBuild, 6)
        XCTAssertEqual(relaunchedUpdater.availableUpdate?.latestBuild, 6)
    }

    // MARK: - 7. URL Scheme & Manifest Security Validation

    func testStartInstallRejectsUnsafeSchemesAndMalformedItmsURLs() async {
        let openedURLs = LockedState<[URL]>([])
        let updater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
            currentBuild: 4,
            currentVersion: "1.0",
            userDefaults: makeDefaults(),
            urlOpener: { url in
                openedURLs.withLock { $0.append(url) }
                return true
            }
        )

        let unsafeURLStrings: [String?] = [
            nil,
            "javascript:alert(1)",
            "http://openota.example.com/ota/dl/mygame/a.ipa",
            "https://openota.example.com/ota/m/mygame/rel.plist",
            "tel:10086",
            "sms:10086",
            "file:///etc/passwd",
            "itms-services://evil.com/?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist",
            "itms-services://?action=download-manifest&url=http%3A%2F%2Finsecure.example.com%2Fm.plist",
            "itms-services://?action=download-manifest&url=javascript%3Aalert(1)",
            "itms-services://?action=other&url=https%3A%2F%2Fopenota.example.com%2Fm.plist",
            "itms-services://?action=download-manifest",
        ]

        for raw in unsafeURLStrings {
            let update = OTAUpdateInfo(
                slug: "mygame",
                displayName: "示例游戏",
                bundleId: "com.example.mygame",
                latestVersion: "1.0",
                latestBuild: 5,
                updateAvailable: true,
                installURL: raw.flatMap(URL.init(string:))
            )
            let ok = await updater.startInstall(update)
            XCTAssertFalse(ok, "Expected startInstall to reject unsafe URL: \(raw ?? "nil")")
            XCTAssertFalse(updater.didRequestInstall)
        }

        XCTAssertTrue(openedURLs.current.isEmpty, "URL opener must never be invoked for rejected URLs")
    }

    func testStartInstallAcceptsValidItmsServicesURLAndUpdatesState() async {
        let openedURLs = LockedState<[URL]>([])
        let validURLs = [
            // Standard encoded FRP endpoint URL
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fota%2Fm%2Fmygame%2Frel_5.plist%3Fexp%3D1999999999%26sig%3D0123456789abcdef",
            // Explicit :443 matches default HTTPS port on openota.example.com
            "itms-services://?action=download-manifest&url=https%3A%2F%2FOPENOTA.EXAMPLE.COM%3A443%2Fota%2Fm%2Fmygame%2Frel_5.plist",
            // Secondary IPv6 configured port :20000
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fota.example.com%3A20000%2Fota%2Fm%2Fmygame%2Frel_5.plist%3Fexp%3D1999999999%26sig%3Dabcd",
            // Root slash outer path + reversed query parameter order
            "itms-services:///?url=https%3A%2F%2Fopenota.example.com%2Fota%2Fm%2Fmygame%2Frel_5.plist&action=download-manifest",
        ].map { URL(string: $0)! }

        let updater = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
            currentBuild: 4,
            currentVersion: "1.0",
            userDefaults: makeDefaults(),
            urlOpener: { url in
                openedURLs.withLock { $0.append(url) }
                return true
            }
        )

        for validURL in validURLs {
            let update = OTAUpdateInfo(
                slug: "mygame",
                displayName: "示例游戏",
                bundleId: "com.example.mygame",
                latestVersion: "1.0",
                latestBuild: 5,
                updateAvailable: true,
                installURL: validURL
            )
            let ok = await updater.startInstall(update)
            XCTAssertTrue(ok, "Expected valid installURL to succeed: \(validURL.absoluteString)")
        }

        XCTAssertTrue(updater.didRequestInstall)
        XCTAssertEqual(openedURLs.current, validURLs)
    }

    func testDEFECT_D001_StructuralSmugglingAndParameterPollutionRejected() async {
        let openedURLs = LockedState<[URL]>([])
        let config = OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok")
        let updater = FamilyOTAUpdater(
            config: config,
            currentBuild: 4,
            currentVersion: "1.0",
            userDefaults: makeDefaults(),
            urlOpener: { url in
                openedURLs.withLock { $0.append(url) }
                return true
            }
        )

        let smugglingVectors: [(name: String, url: String)] = [
            (
                "unencoded &sig= splits outer query",
                "itms-services://?action=download-manifest&url=https://openota.example.com/ota/m/mygame/rel_5.plist?exp=1999&sig=deadbeef"
            ),
            (
                "duplicate url (HPP)",
                "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist&url=https%3A%2F%2Fevil.com%2Fpwn.plist"
            ),
            (
                "duplicate action (HPP)",
                "itms-services://?action=download-manifest&action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist"
            ),
            (
                "extra query parameter",
                "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist&extra=1"
            ),
            (
                "trailing ampersand empty segment",
                "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist&"
            ),
            (
                "outer userinfo",
                "itms-services://user@?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist"
            ),
            (
                "outer user:password",
                "itms-services://user:pass@?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist"
            ),
            (
                "outer port",
                "itms-services://:443?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist"
            ),
            (
                "outer non-empty path",
                "itms-services:///smuggled/path?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist"
            ),
            (
                "outer fragment smuggling",
                "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist#fragment"
            ),
            (
                "inner encoded fragment smuggling",
                "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%2Fm.plist%23fragment"
            ),
        ]

        for vector in smugglingVectors {
            let parsedURL = URL(string: vector.url)
            XCTAssertNotNil(parsedURL, "Test vector must parse as URL: \(vector.name)")
            XCTAssertFalse(
                FamilyOTAUpdater.isValidInstallURL(parsedURL),
                "1-arg isValidInstallURL must reject \(vector.name)"
            )
            XCTAssertFalse(
                FamilyOTAUpdater.isValidInstallURL(parsedURL, allowedEndpoints: config.endpoints),
                "2-arg isValidInstallURL must reject \(vector.name)"
            )

            let update = OTAUpdateInfo(
                slug: "mygame",
                displayName: "示例游戏",
                bundleId: "com.example.mygame",
                latestVersion: "1.0",
                latestBuild: 5,
                updateAvailable: true,
                installURL: parsedURL
            )
            let ok = await updater.startInstall(update)
            XCTAssertFalse(ok, "startInstall must reject \(vector.name)")
        }

        XCTAssertTrue(openedURLs.current.isEmpty)
        XCTAssertFalse(updater.didRequestInstall)
    }

    func testDEFECT_D002_ArbitraryExternalHostsAndUserinfoSpoofingRejected() async {
        let openedURLs = LockedState<[URL]>([])
        let config = OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok")

        // Inner userinfo spoofing must be rejected unconditionally even by 1-arg isValidInstallURL
        let userinfoVectors = [
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%40evil.com%2Fpwn.plist",
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fuser%3Apass%40openota.example.com%2Fpwn.plist",
            "itms-services://?action=download-manifest&url=https%3A%2F%2F%40openota.example.com%2Fpwn.plist",
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%5C%40evil.com%2Fpwn.plist",
        ]
        for raw in userinfoVectors {
            let url = URL(string: raw)!
            XCTAssertFalse(FamilyOTAUpdater.isValidInstallURL(url), "1-arg must reject userinfo spoofing: \(raw)")
            XCTAssertFalse(FamilyOTAUpdater.isValidInstallURL(url, allowedEndpoints: config.endpoints))
        }

        // Untrusted HTTPS origins & port mismatches must be rejected by origin pinning in checkIfNeeded & startInstall
        let untrustedOriginVectors = [
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fevil.com%2Fpwn.plist",
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com.evil.com%2Fpwn.plist",
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fota.example.com%2Fota%2Fm%2Fmygame%2Frel.plist", // port 443 != 20000
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fota.example.com%3A8443%2Fota%2Fm%2Fmygame%2Frel.plist",
            "itms-services://?action=download-manifest&url=https%3A%2F%2Fopenota.example.com%3A20000%2Fota%2Fm%2Fmygame%2Frel.plist",
        ] + userinfoVectors

        for raw in untrustedOriginVectors {
            let url = URL(string: raw)!
            XCTAssertFalse(
                FamilyOTAUpdater.isValidInstallURL(url, allowedEndpoints: config.endpoints),
                "Origin-pinned validator must reject: \(raw)"
            )

            // 1) Reject in applyEvaluatedUpdate / checkIfNeeded
            let payload = Self.makeCheckJSON(currentBuild: 4, latestBuild: 5, installURL: raw)
            let session = makeSession { req in (Self.httpResponse(url: req.url!), payload) }
            let updater = FamilyOTAUpdater(
                config: config,
                currentBuild: 4,
                currentVersion: "1.0",
                urlSession: session,
                userDefaults: makeDefaults(),
                urlOpener: { opened in
                    openedURLs.withLock { $0.append(opened) }
                    return true
                }
            )
            let checked = await updater.checkIfNeeded()
            XCTAssertNil(checked, "checkIfNeeded must reject untrusted install_url: \(raw)")
            XCTAssertNil(updater.availableUpdate)

            // 2) Reject in startInstall
            let directUpdate = OTAUpdateInfo(
                slug: "mygame",
                displayName: "示例游戏",
                bundleId: "com.example.mygame",
                latestVersion: "1.0",
                latestBuild: 5,
                updateAvailable: true,
                installURL: url
            )
            let started = await updater.startInstall(directUpdate)
            XCTAssertFalse(started, "startInstall must reject untrusted install_url: \(raw)")
        }

        XCTAssertTrue(openedURLs.current.isEmpty)
    }

    // MARK: - 8. Extra Hardening & Formatting

    func testServerReturningInvalidInstallURLOrMismatchedSlugIsIgnoredSilently() async {
        // Case A: mismatched slug
        let wrongSlugPayload = Self.makeCheckJSON(slug: "other-app", currentBuild: 4, latestBuild: 5)
        let sessionA = makeSession { req in (Self.httpResponse(url: req.url!), wrongSlugPayload) }
        let updaterA = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: sessionA,
            userDefaults: makeDefaults()
        )
        let resultA = await updaterA.checkIfNeeded()
        XCTAssertNil(resultA)

        // Case B: server returned non-itms-services install URL
        let badURLPayload = Self.makeCheckJSON(
            slug: "mygame",
            currentBuild: 4,
            latestBuild: 5,
            installURL: "https://openota.example.com/not-itms"
        )
        let sessionB = makeSession { req in (Self.httpResponse(url: req.url!), badURLPayload) }
        let updaterB = FamilyOTAUpdater(
            config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: "tok"),
            currentBuild: 4,
            currentVersion: "1.0",
            urlSession: sessionB,
            userDefaults: makeDefaults()
        )
        let resultB = await updaterB.checkIfNeeded()
        XCTAssertNil(resultB)
    }

    func testFormattingHelpersProduceExpectedChineseCopy() {
        let update = OTAUpdateInfo(
            slug: "mygame",
            displayName: "示例游戏",
            bundleId: "com.example.mygame",
            latestVersion: "1.0",
            latestBuild: 5,
            updateAvailable: true,
            releaseNotes: "  修复闪退并新增猫咪互动  ",
            ipaSizeBytes: 12_500_000
        )

        XCTAssertEqual(OTAUpdateFormatting.versionHeadline(for: update), "发现新版本 v1.0 (Build 5)")
        XCTAssertEqual(OTAUpdateFormatting.shortVersionLabel(for: update), "v1.0 (Build 5)")
        XCTAssertEqual(OTAUpdateFormatting.normalizedReleaseNotes(for: update), "修复闪退并新增猫咪互动")
        XCTAssertNotNil(OTAUpdateFormatting.formattedFileSize(update.ipaSizeBytes))
        XCTAssertNil(OTAUpdateFormatting.formattedFileSize(0))

        let alreadyPrefixed = OTAUpdateInfo(
            slug: "mygame",
            displayName: "示例游戏",
            bundleId: "com.example.mygame",
            latestVersion: "v2.1.0",
            latestBuild: 12,
            updateAvailable: true,
            releaseNotes: ""
        )
        XCTAssertEqual(OTAUpdateFormatting.versionHeadline(for: alreadyPrefixed), "发现新版本 v2.1.0 (Build 12)")
        XCTAssertEqual(OTAUpdateFormatting.normalizedReleaseNotes(for: alreadyPrefixed), OTAUpdateFormatting.defaultReleaseNotes)
    }
}
