import Foundation
import Security
import StoreCore

/// Secure iOS Keychain storage for session cookies (`xb_ota_session`) and optional Owner LAN Admin Token.
/// Strictly uses `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly` and never persists secrets to `UserDefaults`.
public final class KeychainStore: SecureSecretStoring, Sendable {
    public enum Account: String, Sendable {
        case sessionToken = "xb_ota_session_token"
        case ownerAdminToken = "xb_ota_owner_admin_token"
    }

    private let service: String

    public init(service: String = "com.example.ota.store.keychain") {
        self.service = service
    }

    public func readSecret(account: String) -> String? {
        let query: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account,
            kSecMatchLimit: kSecMatchLimitOne,
            kSecReturnData: true,
        ]
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        guard status == errSecSuccess,
              let data = result as? Data,
              let value = String(data: data, encoding: .utf8),
              !value.isEmpty else {
            return nil
        }
        return value
    }

    @discardableResult
    public func saveSecret(_ value: String, account: String) -> Bool {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let data = trimmed.data(using: .utf8) else {
            deleteSecret(account: account)
            return false
        }

        // Remove any prior item to guarantee clean attribute updates
        deleteSecret(account: account)

        let query: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account,
            kSecAttrAccessible: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
            kSecValueData: data,
        ]
        let status = SecItemAdd(query as CFDictionary, nil)
        return status == errSecSuccess
    }

    @discardableResult
    public func deleteSecret(account: String) -> Bool {
        let query: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: service,
            kSecAttrAccount: account,
        ]
        let status = SecItemDelete(query as CFDictionary)
        return status == errSecSuccess || status == errSecItemNotFound
    }

    public func read(_ account: Account) -> String? {
        readSecret(account: account.rawValue)
    }

    @discardableResult
    public func save(_ value: String, for account: Account) -> Bool {
        saveSecret(value, account: account.rawValue)
    }

    @discardableResult
    public func delete(_ account: Account) -> Bool {
        deleteSecret(account: account.rawValue)
    }

    public func hasValue(for account: Account) -> Bool {
        read(account) != nil
    }
}
