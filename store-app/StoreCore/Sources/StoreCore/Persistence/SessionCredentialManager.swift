import Foundation

/// Minimal protocol abstracting secure secret storage (backed by iOS Keychain in production
/// and an in-memory store in unit tests).
public protocol SecureSecretStoring: Sendable {
    func readSecret(account: String) -> String?
    @discardableResult func saveSecret(_ value: String, account: String) -> Bool
    @discardableResult func deleteSecret(account: String) -> Bool
}

/// Manages cross-account credential hygiene for `xb_ota_session` and Owner `ownerAdminToken`.
///
/// Security guarantees (`DEFECT-STORE-003`):
/// - `clearAllOnLogout()` ALWAYS deletes BOTH `sessionToken` AND `ownerAdminToken`.
/// - `applyLogin(sessionToken:role:)` deletes `ownerAdminToken` whenever `role != .owner`.
/// - `enforceRolePolicy(_:)` deletes any residual `ownerAdminToken` whenever `role != .owner`.
public struct SessionCredentialManager: Sendable {
    public static let sessionTokenAccount = "xb_ota_session_token"
    public static let ownerAdminTokenAccount = "xb_ota_owner_admin_token"

    private let store: any SecureSecretStoring

    public init(store: any SecureSecretStoring) {
        self.store = store
    }

    public func readSessionToken() -> String? {
        store.readSecret(account: Self.sessionTokenAccount)
    }

    public func readOwnerAdminToken() -> String? {
        store.readSecret(account: Self.ownerAdminTokenAccount)
    }

    public func hasOwnerAdminToken() -> Bool {
        readOwnerAdminToken() != nil
    }

    public func saveOwnerAdminToken(_ token: String) -> Bool {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            store.deleteSecret(account: Self.ownerAdminTokenAccount)
            return false
        }
        return store.saveSecret(trimmed, account: Self.ownerAdminTokenAccount)
    }

    public func clearOwnerAdminToken() {
        store.deleteSecret(account: Self.ownerAdminTokenAccount)
    }

    /// Saves the newly authenticated session token and enforces role-based admin token hygiene.
    public func applyLogin(sessionToken: String, role: UserRole) {
        store.saveSecret(sessionToken, account: Self.sessionTokenAccount)
        enforceRolePolicy(role)
    }

    /// Ensures non-owner roles never retain a residual `ownerAdminToken` in Keychain.
    public func enforceRolePolicy(_ role: UserRole) {
        if !role.isOwner {
            store.deleteSecret(account: Self.ownerAdminTokenAccount)
        }
    }

    /// Wipes ALL sensitive credentials (`sessionToken` and `ownerAdminToken`) on logout or 401 expiry.
    public func clearAllOnLogout() {
        store.deleteSecret(account: Self.sessionTokenAccount)
        store.deleteSecret(account: Self.ownerAdminTokenAccount)
    }
}
