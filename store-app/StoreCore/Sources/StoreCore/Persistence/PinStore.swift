import Foundation

/// Persists user-pinned app slugs for quick access across 20–30+ apps.
public final class PinStore {
    private let defaults: UserDefaults
    private let storageKey: String
    private var slugs: Set<String>

    public init(
        userDefaults: UserDefaults = .standard,
        storageKey: String = "com.example.ota.store.pinnedSlugs.v1"
    ) {
        self.defaults = userDefaults
        self.storageKey = storageKey
        let saved = userDefaults.stringArray(forKey: storageKey) ?? []
        self.slugs = Set(saved)
    }

    public var pinnedSlugs: Set<String> {
        slugs
    }

    public func isPinned(_ slug: String) -> Bool {
        slugs.contains(slug)
    }

    @discardableResult
    public func togglePin(_ slug: String) -> Bool {
        if slugs.contains(slug) {
            slugs.remove(slug)
            persist()
            return false
        } else {
            slugs.insert(slug)
            persist()
            return true
        }
    }

    public func setPinned(_ slug: String, pinned: Bool) {
        if pinned {
            slugs.insert(slug)
        } else {
            slugs.remove(slug)
        }
        persist()
    }

    private func persist() {
        defaults.set(Array(slugs).sorted(), forKey: storageKey)
    }
}
