# FamilyOTAUpdater

Lightweight, zero-dependency Swift Package for private family iOS OTA in-app updates (`itms-services://`).

- **Platforms**: iOS 16+, macOS 13+ (enables fast native `swift test` on macOS)
- **Dependencies**: None (Foundation, Combine, SwiftUI, UIKit)
- **Safety Guarantees**:
  - Automatic dual-endpoint failover (`https://openota.example.com` → `https://ota.example.com:20000`)
  - Completely silent on offline, timeout, 401, malformed JSON, or misconfiguration (never shows error popups)
  - Client-side build regression guard (`updateAvailable && latestBuild > currentBuild`)
  - Strict `itms-services://?action=download-manifest&url=https://...` scheme & manifest validation
  - Persisted throttle & per-build dismiss memory in `UserDefaults`, namespaced by `appSlug`

## SwiftUI Integration (~5 Lines)

```swift
import FamilyOTAUpdater
import SwiftUI

@main
struct MyFamilyApp: App {
    @StateObject private var updater = FamilyOTAUpdater(
        config: OTAUpdateConfiguration(
            appSlug: "mygame",
            clientToken: Bundle.main.infoDictionary?["OTAAppToken"] as? String ?? ""
        )
    )

    var body: some Scene {
        WindowGroup {
            ContentView()
                .otaUpdateAlert(updater: updater, checkOnAppear: true)
        }
    }
}
```

Or display a compact warm top banner instead of a sheet:

```swift
VStack(spacing: 0) {
    OTAUpdateBannerView(updater: updater)
        .padding(.horizontal, 12)
    MainContentView()
}
.task { _ = await updater.checkIfNeeded() }
```

## UIKit / SpriteKit Integration (~5 Lines)

For UIKit view controllers or SpriteKit games (such as `MyGame`):

```swift
import FamilyOTAUpdater
import UIKit

final class GameViewController: UIViewController {
    private let updater = FamilyOTAUpdater(
        config: OTAUpdateConfiguration(appSlug: "mygame", clientToken: appToken)
    )

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        Task {
            _ = await OTAUpdatePresenter.checkAndPresentIfNeeded(from: self, updater: updater)
        }
    }
}
```

## Running Tests

```bash
swift test
```
