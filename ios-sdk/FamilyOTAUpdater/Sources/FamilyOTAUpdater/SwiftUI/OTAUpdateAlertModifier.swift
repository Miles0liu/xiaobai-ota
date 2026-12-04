#if canImport(SwiftUI)
import SwiftUI

private struct OTAUpdateSheetItem: Identifiable, Equatable {
    let update: OTAUpdateInfo
    var id: String {
        "\(update.slug)-\(update.latestBuild)-\(update.releaseId ?? "")"
    }
}

/// ViewModifier that automatically presents a warm, family-friendly update sheet
/// whenever `updater.availableUpdate` becomes non-nil.
public struct OTAUpdateAlertModifier: ViewModifier {
    @ObservedObject private var updater: FamilyOTAUpdater
    private let checkOnAppear: Bool

    @State private var presentedItem: OTAUpdateSheetItem?
    @State private var closedInSessionBuild: Int?

    public init(updater: FamilyOTAUpdater, checkOnAppear: Bool = false) {
        self.updater = updater
        self.checkOnAppear = checkOnAppear
    }

    public func body(content: Content) -> some View {
        content
            .onAppear {
                syncPresentation(with: updater.availableUpdate)
                if checkOnAppear {
                    Task {
                        _ = await updater.checkIfNeeded()
                    }
                }
            }
            .onReceive(updater.$availableUpdate) { update in
                syncPresentation(with: update)
            }
            .sheet(item: $presentedItem, onDismiss: handleSheetDismiss) { item in
                sheetBody(for: item.update)
            }
    }

    @ViewBuilder
    private func sheetBody(for update: OTAUpdateInfo) -> some View {
        #if os(iOS)
        OTAUpdateSheetView(updater: updater, update: update) {
            closedInSessionBuild = update.latestBuild
            presentedItem = nil
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(update.forceUpdate ? .hidden : .visible)
        .interactiveDismissDisabled(update.forceUpdate)
        #else
        OTAUpdateSheetView(updater: updater, update: update) {
            closedInSessionBuild = update.latestBuild
            presentedItem = nil
        }
        .frame(minWidth: 360, minHeight: 380)
        .interactiveDismissDisabled(update.forceUpdate)
        #endif
    }

    private func syncPresentation(with update: OTAUpdateInfo?) {
        guard let update else {
            presentedItem = nil
            return
        }
        if !update.forceUpdate && closedInSessionBuild == update.latestBuild {
            return
        }
        let next = OTAUpdateSheetItem(update: update)
        if presentedItem != next {
            presentedItem = next
        }
    }

    private func handleSheetDismiss() {
        guard let update = updater.availableUpdate else { return }
        if !updater.didRequestInstall && !update.forceUpdate && closedInSessionBuild != update.latestBuild {
            updater.dismiss(update)
        }
    }
}

public extension View {
    /// Automatically shows a friendly update sheet whenever `updater.availableUpdate` is available.
    ///
    /// Example:
    /// ```swift
    /// GameView()
    ///     .otaUpdateAlert(updater: updater)
    /// ```
    func otaUpdateAlert(
        updater: FamilyOTAUpdater,
        checkOnAppear: Bool = false
    ) -> some View {
        modifier(OTAUpdateAlertModifier(updater: updater, checkOnAppear: checkOnAppear))
    }
}
#endif
