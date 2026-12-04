import SwiftUI

@main
struct XBOTACanaryApp: App {
    private let identity: CanaryAppIdentity
    @StateObject private var saveStore: SaveStore
    @StateObject private var updater: CanaryOTAUpdater

    init() {
        let currentIdentity = CanaryAppIdentity.current()
        self.identity = currentIdentity
        _saveStore = StateObject(wrappedValue: SaveStore(currentBuild: currentIdentity.buildNumber))
        _updater = StateObject(
            wrappedValue: CanaryOTAUpdater(
                config: .fromBundle(),
                identity: currentIdentity
            )
        )
    }

    var body: some Scene {
        WindowGroup {
            ContentView(saveStore: saveStore, updater: updater, identity: identity)
                .task {
                    await updater.checkForUpdates(manual: false)
                }
        }
    }
}
