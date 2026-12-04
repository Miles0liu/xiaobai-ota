import SwiftUI

@main
struct XiaobaiStoreApp: App {
    @State private var state = StoreAppState()

    var body: some Scene {
        WindowGroup {
            RootView(state: state)
                .task {
                    await state.bootstrap()
                }
                .onOpenURL { url in
                    Task {
                        await state.handleDeepLink(url)
                    }
                }
        }
    }
}
