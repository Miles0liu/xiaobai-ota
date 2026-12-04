import SwiftUI

/// Root container switching seamlessly between Restoring Splash, Zero-Leak Login Gate, and the 3-Tab Store Shell.
public struct RootView: View {
    @Bindable var state: StoreAppState
    @State private var selectedTab: StoreTab = .discover
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    public enum StoreTab: Hashable {
        case discover
        case updates
        case account
    }

    public init(state: StoreAppState) {
        self.state = state
    }

    public var body: some View {
        ZStack(alignment: .top) {
            Group {
                switch state.authState {
                case .restoring:
                    restoringLaunchView
                case .unauthenticated:
                    LoginGateView(state: state)
                case .authenticated:
                    authenticatedTabShell
                }
            }
            .animation(reduceMotion ? nil : .easeInOut(duration: 0.24), value: state.authState)

            if let toast = state.toast {
                toastOverlay(toast)
                    .padding(.top, 10)
                    .padding(.horizontal, 16)
                    .transition(reduceMotion ? .opacity : .move(edge: .top).combined(with: .opacity))
                    .zIndex(100)
            }
        }
        .sheet(item: $state.activeInstallGuide) { guide in
            InstallGuideSheet(context: guide) {
                Task { await state.retryInstallGuide(guide) }
            }
        }
    }

    private var authenticatedTabShell: some View {
        TabView(selection: $selectedTab) {
            DiscoverView(state: state)
                .tabItem {
                    Label("商店", systemImage: "bag.fill")
                }
                .tag(StoreTab.discover)

            UpdatesView(state: state)
                .tabItem {
                    Label("更新", systemImage: "arrow.down.circle.fill")
                }
                .badge(state.pendingUpdatesBadgeCount)
                .tag(StoreTab.updates)

            AccountOpsView(state: state)
                .tabItem {
                    Label("我的", systemImage: "person.crop.circle.fill")
                }
                .tag(StoreTab.account)
        }
    }

    private var restoringLaunchView: some View {
        VStack(spacing: 18) {
            ZStack {
                RoundedRectangle(cornerRadius: 22, style: .continuous)
                    .fill(
                        LinearGradient(
                            colors: [
                                Color(red: 0.25, green: 0.70, blue: 1.0),
                                Color(red: 0.09, green: 0.46, blue: 0.99),
                                Color(red: 0.12, green: 0.24, blue: 0.84),
                            ],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                    )
                    .frame(width: 78, height: 78)
                    .shadow(color: Color.accentColor.opacity(0.28), radius: 16, x: 0, y: 8)

                Image(systemName: "bag.fill")
                    .font(.system(size: 36, weight: .semibold))
                    .foregroundStyle(.white)
            }

            VStack(spacing: 6) {
                Text("小白商店")
                    .font(.title2.bold())
                HStack(spacing: 8) {
                    ProgressView()
                        .controlSize(.small)
                    Text("正在优选最快家庭通道…")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(.systemGroupedBackground).ignoresSafeArea())
    }

    private func toastOverlay(_ toast: ToastMessage) -> some View {
        HStack(spacing: 8) {
            Image(systemName: toastIcon(toast.style))
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(toastColor(toast.style))

            Text(toast.text)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(.primary)
                .lineLimit(2)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 11)
        .background(.regularMaterial, in: Capsule())
        .overlay(
            Capsule()
                .strokeBorder(Color.primary.opacity(0.08), lineWidth: 0.75)
        )
        .shadow(color: Color.black.opacity(0.12), radius: 14, x: 0, y: 6)
        .allowsHitTesting(false)
    }

    private func toastIcon(_ style: ToastMessage.Style) -> String {
        switch style {
        case .info: return "info.circle.fill"
        case .success: return "checkmark.circle.fill"
        case .warning: return "exclamationmark.triangle.fill"
        case .error: return "xmark.octagon.fill"
        }
    }

    private func toastColor(_ style: ToastMessage.Style) -> Color {
        switch style {
        case .info: return .accentColor
        case .success: return .green
        case .warning: return .orange
        case .error: return .red
        }
    }
}
