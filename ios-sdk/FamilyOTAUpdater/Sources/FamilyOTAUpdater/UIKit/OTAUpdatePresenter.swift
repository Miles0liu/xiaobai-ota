#if canImport(UIKit) && !os(watchOS)
import UIKit
#if canImport(SwiftUI)
import SwiftUI
#endif

/// UIKit / SpriteKit bridge for presenting OTA updates in ~5 lines of Swift without adopting SwiftUI.
///
/// Example (inside a UIViewController or SpriteKit scene host):
/// ```swift
/// let updater = FamilyOTAUpdater(config: .init(appSlug: "mygame", clientToken: token))
/// Task {
///     if await updater.checkIfNeeded() != nil {
///         OTAUpdatePresenter.presentIfAvailable(from: self, updater: updater)
///     }
/// }
/// ```
@MainActor
public enum OTAUpdatePresenter {
    /// Presents the warm OTA update sheet if `updater.availableUpdate` is populated.
    ///
    /// - Returns: `true` if a prompt was presented; `false` if no update is available or a prompt is already visible.
    @discardableResult
    public static func presentIfAvailable(
        from viewController: UIViewController,
        updater: FamilyOTAUpdater
    ) -> Bool {
        guard let update = updater.availableUpdate else {
            return false
        }

        let host = topMostViewController(from: viewController)
        if host is OTAUpdateHostingController {
            return false
        }

        #if canImport(SwiftUI)
        let controller = OTAUpdateHostingController(updater: updater, update: update)
        controller.modalPresentationStyle = .pageSheet
        controller.isModalInPresentation = update.forceUpdate
        if let sheet = controller.sheetPresentationController {
            sheet.detents = [.medium(), .large()]
            sheet.prefersGrabberVisible = !update.forceUpdate
            sheet.prefersScrollingExpandsWhenScrolledToEdge = true
            sheet.preferredCornerRadius = 22
        }
        host.present(controller, animated: true)
        return true
        #else
        presentFallbackAlert(from: host, updater: updater, update: update)
        return true
        #endif
    }

    /// Convenience overload for SpriteKit `SKView` or any `UIView` attached to a window.
    @discardableResult
    public static func presentIfAvailable(
        from view: UIView,
        updater: FamilyOTAUpdater
    ) -> Bool {
        guard let root = view.window?.rootViewController else {
            return false
        }
        return presentIfAvailable(from: root, updater: updater)
    }

    /// Checks for updates and presents the update sheet if a newer build is available.
    @discardableResult
    public static func checkAndPresentIfNeeded(
        from viewController: UIViewController,
        updater: FamilyOTAUpdater,
        force: Bool = false
    ) async -> Bool {
        guard await updater.checkIfNeeded(force: force) != nil else {
            return false
        }
        return presentIfAvailable(from: viewController, updater: updater)
    }

    private static func topMostViewController(from base: UIViewController) -> UIViewController {
        var current = base
        while let presented = current.presentedViewController, !presented.isBeingDismissed {
            current = presented
        }
        return current
    }

    #if !canImport(SwiftUI)
    private static func presentFallbackAlert(
        from host: UIViewController,
        updater: FamilyOTAUpdater,
        update: OTAUpdateInfo
    ) {
        let sizeSuffix = OTAUpdateFormatting.formattedFileSize(update.ipaSizeBytes).map { "（\($0)）" } ?? ""
        let message = "\(OTAUpdateFormatting.normalizedReleaseNotes(for: update))\n\n\(OTAUpdateFormatting.saveAssuranceBadge)\(sizeSuffix)"
        let alert = UIAlertController(
            title: OTAUpdateFormatting.versionHeadline(for: update),
            message: message,
            preferredStyle: .alert
        )
        alert.addAction(UIAlertAction(title: OTAUpdateFormatting.installButtonTitle, style: .default) { _ in
            Task { @MainActor in
                let opened = await updater.startInstall(update)
                if opened {
                    let hint = UIAlertController(
                        title: "正在准备安装",
                        message: OTAUpdateFormatting.postTapInstallHint,
                        preferredStyle: .alert
                    )
                    hint.addAction(UIAlertAction(title: OTAUpdateFormatting.doneButtonTitle, style: .default))
                    host.present(hint, animated: true)
                }
            }
        })
        if !update.forceUpdate {
            alert.addAction(UIAlertAction(title: OTAUpdateFormatting.dismissButtonTitle, style: .cancel) { _ in
                updater.dismiss(update)
            })
        }
        host.present(alert, animated: true)
    }
    #endif
}

#if canImport(SwiftUI)
@MainActor
private final class OTAUpdateDismissBox {
    var onClose: (@MainActor () -> Void)?
}

@MainActor
private final class OTAUpdateHostingController: UIHostingController<OTAUpdateSheetView>, UIAdaptivePresentationControllerDelegate {
    private let updater: FamilyOTAUpdater
    private let update: OTAUpdateInfo
    private var closedExplicitly = false

    init(updater: FamilyOTAUpdater, update: OTAUpdateInfo) {
        self.updater = updater
        self.update = update
        let box = OTAUpdateDismissBox()
        let sheetView = OTAUpdateSheetView(updater: updater, update: update) {
            box.onClose?()
        }
        super.init(rootView: sheetView)
        box.onClose = { [weak self] in
            self?.closedExplicitly = true
            self?.dismiss(animated: true)
        }
        presentationController?.delegate = self
    }

    @available(*, unavailable)
    required init?(coder aDecoder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        presentationController?.delegate = self
    }

    func presentationControllerDidDismiss(_ presentationController: UIPresentationController) {
        if !closedExplicitly && !updater.didRequestInstall && !update.forceUpdate {
            updater.dismiss(update)
        }
    }
}
#endif
#endif
