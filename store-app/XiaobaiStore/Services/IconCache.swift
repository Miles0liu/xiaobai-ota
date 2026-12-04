import Foundation
import StoreCore
import UIKit

/// Rejects HTTP redirects on icon fetches so a validated `example.com` icon URL can never be redirected off-origin.
private final class IconNoRedirectDelegate: NSObject, URLSessionTaskDelegate, Sendable {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

/// Thread-safe NSCache wrapper (`NSCache` is explicitly thread-safe per Apple Foundation docs).
private final class ThreadSafeImageCache: @unchecked Sendable {
    private let storage: NSCache<NSString, UIImage> = {
        let cache = NSCache<NSString, UIImage>()
        cache.countLimit = 120
        cache.totalCostLimit = 48 * 1024 * 1024
        return cache
    }()

    func image(forKey key: String) -> UIImage? {
        storage.object(forKey: key as NSString)
    }

    func store(_ image: UIImage, forKey key: String, cost: Int) {
        storage.setObject(image, forKey: key as NSString, cost: max(1, cost))
    }

    func removeAll() {
        storage.removeAllObjects()
    }
}

/// High-performance two-tier (NSCache memory + `Caches/AppIcons/` disk) app icon cache.
/// Enforces `IconURLValidator` trusted-origin pinning, no-redirect transport, 5 MiB download cap,
/// PNG magic header verification, and strict ASCII cache keys.
public actor IconCache {
    public static let shared = IconCache()
    public static let maxIconBytes: Int = 5 * 1024 * 1024

    private static let pngSignature: [UInt8] = [0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]

    private nonisolated let memoryCache = ThreadSafeImageCache()
    private let session: URLSession

    private let diskDirectory: URL
    private var inFlightTasks: [String: Task<UIImage?, Never>] = [:]

    public init() {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 10
        cfg.timeoutIntervalForResource = 15
        cfg.httpCookieStorage = nil
        cfg.httpShouldSetCookies = false
        cfg.urlCache = nil
        self.session = URLSession(configuration: cfg, delegate: IconNoRedirectDelegate(), delegateQueue: nil)

        let caches = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        let dir = caches.appendingPathComponent("AppIcons", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        self.diskDirectory = dir
    }

    /// Synchronous fast-path check for already-loaded icons in memory.
    public nonisolated func cachedMemoryImage(cacheKey: String) -> UIImage? {
        let safeKey = Self.sanitizeKey(cacheKey)
        return memoryCache.image(forKey: safeKey)
    }

    public func image(for url: URL, cacheKey: String) async -> UIImage? {
        // Enforce strict trusted-origin & /ota/icon/ path validation BEFORE any cache/network work.
        guard IconURLValidator.isValid(url) else {
            return nil
        }

        let safeKey = Self.sanitizeKey(cacheKey)

        // 1. Memory cache hit
        if let mem = memoryCache.image(forKey: safeKey) {
            return mem
        }

        // 2. Disk cache hit
        let diskURL = diskDirectory.appendingPathComponent("\(safeKey).png")
        if let data = try? Data(contentsOf: diskURL),
           data.count <= Self.maxIconBytes,
           Self.isValidPNGData(data),
           let diskImage = UIImage(data: data) {
            storeInMemory(diskImage, forKey: safeKey)
            return diskImage
        }

        // 3. Deduplicate concurrent downloads for the same icon key
        if let existingTask = inFlightTasks[safeKey] {
            return await existingTask.value
        }

        let sessionRef = self.session
        let maxBytes = Self.maxIconBytes
        let task = Task<UIImage?, Never> {
            var req = URLRequest(url: url)
            req.httpMethod = "GET"
            req.cachePolicy = .reloadIgnoringLocalCacheData
            guard let (data, resp) = try? await sessionRef.data(for: req),
                  let http = resp as? HTTPURLResponse,
                  http.statusCode == 200 else {
                return nil
            }
            if http.expectedContentLength > 0 && http.expectedContentLength > Int64(maxBytes) {
                return nil
            }
            guard data.count > 0,
                  data.count <= maxBytes,
                  Self.isValidPNGData(data),
                  let image = UIImage(data: data) else {
                return nil
            }
            try? data.write(to: diskURL, options: [.atomic])
            return image
        }

        inFlightTasks[safeKey] = task
        let fetched = await task.value
        inFlightTasks[safeKey] = nil

        if let fetched {
            storeInMemory(fetched, forKey: safeKey)
        }
        return fetched
    }

    public func cacheByteSize() -> Int64 {
        guard let files = try? FileManager.default.contentsOfDirectory(
            at: diskDirectory,
            includingPropertiesForKeys: [.fileSizeKey],
            options: [.skipsHiddenFiles]
        ) else {
            return 0
        }
        var total: Int64 = 0
        for file in files {
            if let values = try? file.resourceValues(forKeys: [.fileSizeKey]),
               let size = values.fileSize {
                total += Int64(size)
            }
        }
        return total
    }

    public func clearAll() {
        memoryCache.removeAll()
        inFlightTasks.values.forEach { $0.cancel() }
        inFlightTasks.removeAll()
        if let files = try? FileManager.default.contentsOfDirectory(at: diskDirectory, includingPropertiesForKeys: nil) {
            for file in files {
                try? FileManager.default.removeItem(at: file)
            }
        }
    }

    private func storeInMemory(_ image: UIImage, forKey key: String) {
        let cost = Int(image.size.width * image.size.height * image.scale * image.scale * 4)
        memoryCache.store(image, forKey: key, cost: max(1, cost))
    }

    private static func isValidPNGData(_ data: Data) -> Bool {
        guard data.count >= pngSignature.count else { return false }
        return data.prefix(pngSignature.count).elementsEqual(pngSignature)
    }

    private static func sanitizeKey(_ raw: String) -> String {
        let cleaned = raw.unicodeScalars.map { isASCIIKeyScalar($0) ? Character($0) : "_" }
        let str = String(cleaned)
        return str.isEmpty ? "icon_default" : String(str.prefix(96))
    }

    private static func isASCIIKeyScalar(_ scalar: UnicodeScalar) -> Bool {
        let v = scalar.value
        return (v >= 0x30 && v <= 0x39) // 0-9
            || (v >= 0x41 && v <= 0x5A) // A-Z
            || (v >= 0x61 && v <= 0x7A) // a-z
            || v == 0x5F                // _
            || v == 0x2D                // -
    }
}
