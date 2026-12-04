import StoreCore
import SwiftUI
import UIKit

/// Minimalist, zero-leak authentication gate supporting PIN login, native QR scanning, and clipboard invite links.
public struct LoginGateView: View {
    public enum AuthTab: String, CaseIterable, Identifiable {
        case pin = "访问码登录"
        case magic = "扫码 / 邀请链接"
        public var id: String { rawValue }
    }

    @Bindable var state: StoreAppState
    @State private var selectedTab: AuthTab = .pin
    @State private var pinInput: String = ""
    @State private var isPinVisible: Bool = false
    @State private var magicInput: String = ""
    @State private var showQRScanner: Bool = false
    @FocusState private var focusedField: AuthTab?

    public init(state: StoreAppState) {
        self.state = state
    }

    public var body: some View {
        ZStack {
            // Subtle adaptive atmospheric background
            LinearGradient(
                colors: [
                    Color.accentColor.opacity(0.11),
                    Color(.systemGroupedBackground),
                    Color(.systemGroupedBackground),
                ],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            .ignoresSafeArea()

            ScrollView {
                VStack(spacing: 28) {
                    Spacer(minLength: 36)

                    // Minimalist Hero Identity (ZERO app names or secrets before login)
                    VStack(spacing: 14) {
                        heroEmblem

                        VStack(spacing: 5) {
                            Text("小白商店")
                                .font(.system(size: 32, weight: .bold, design: .rounded))
                                .foregroundStyle(.primary)

                            Text("家庭私有应用中心")
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(.secondary)
                        }
                    }

                    // Auth Card
                    VStack(spacing: 20) {
                        Picker("登录方式", selection: $selectedTab) {
                            ForEach(AuthTab.allCases) { tab in
                                Text(tab.rawValue).tag(tab)
                            }
                        }
                        .pickerStyle(.segmented)
                        .onChange(of: selectedTab) { _, _ in
                            Haptics.selection()
                        }

                        if selectedTab == .pin {
                            pinLoginSection
                        } else {
                            magicInviteSection
                        }

                        if let errorMessage = state.authErrorMessage, !errorMessage.isEmpty {
                            HStack(spacing: 8) {
                                Image(systemName: "exclamationmark.triangle.fill")
                                    .foregroundStyle(.red)
                                Text(errorMessage)
                                    .font(.footnote.weight(.medium))
                                    .foregroundStyle(.red)
                                    .multilineTextAlignment(.leading)
                                Spacer(minLength: 0)
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 10)
                            .background(Color.red.opacity(0.10), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                            .transition(.opacity.combined(with: .move(edge: .top)))
                        }
                    }
                    .padding(20)
                    .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 24, style: .continuous))
                    .shadow(color: Color.black.opacity(0.06), radius: 18, x: 0, y: 8)

                    // Subtle Network Channel Status & Privacy Note
                    VStack(spacing: 10) {
                        ChannelHealthPill(
                            activeChannel: state.activeChannel,
                            latencyMs: state.activeChannelLatencyMs,
                            isProbing: state.isProbingChannels,
                            onTap: {
                                Task { await state.reprobeChannels(showToast: true) }
                            }
                        )

                        Text("零 VPN 直连 · 自动优选家庭内网 / 5G IPv6 / 外网通用通道")
                            .font(.caption)
                            .foregroundStyle(.tertiary)
                            .multilineTextAlignment(.center)
                    }
                    .padding(.top, 4)

                    Spacer(minLength: 24)
                }
                .padding(.horizontal, 22)
            }
            .scrollDismissesKeyboard(.interactively)
        }
        .sheet(isPresented: $showQRScanner) {
            QRScannerSheet { scanned in
                magicInput = scanned
                Task {
                    await state.loginWithMagicInput(scanned)
                }
            }
        }
    }

    private var heroEmblem: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 24, style: .continuous)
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
                .frame(width: 86, height: 86)
                .shadow(color: Color.accentColor.opacity(0.32), radius: 18, x: 0, y: 10)

            Image(systemName: "bag.fill")
                .font(.system(size: 40, weight: .semibold))
                .foregroundStyle(.white)
                .overlay(alignment: .bottom) {
                    Image(systemName: "square.grid.2x2.fill")
                        .font(.system(size: 15, weight: .bold))
                        .foregroundStyle(Color(red: 0.09, green: 0.46, blue: 0.99))
                        .offset(y: -7)
                }
        }
        .accessibilityHidden(true)
    }

    private var pinLoginSection: some View {
        VStack(spacing: 14) {
            HStack(spacing: 10) {
                Image(systemName: "key.fill")
                    .foregroundStyle(.secondary)

                Group {
                    if isPinVisible {
                        TextField("请输入家庭访问码", text: $pinInput)
                    } else {
                        SecureField("请输入家庭访问码", text: $pinInput)
                    }
                }
                .textContentType(.password)
                .submitLabel(.go)
                .focused($focusedField, equals: .pin)
                .onSubmit {
                    submitPIN()
                }

                Button {
                    isPinVisible.toggle()
                    Haptics.lightTap()
                } label: {
                    Image(systemName: isPinVisible ? "eye.slash" : "eye")
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(isPinVisible ? "隐藏访问码" : "显示访问码")
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 13)
            .background(Color(.tertiarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 14, style: .continuous))

            Button {
                submitPIN()
            } label: {
                HStack(spacing: 8) {
                    if state.isAuthenticating {
                        ProgressView()
                            .tint(.white)
                    }
                    Text(state.isAuthenticating ? "正在验证…" : "进入小白商店")
                        .font(.body.weight(.semibold))
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 14)
            }
            .buttonStyle(.borderedProminent)
            .clipShape(Capsule())
            .disabled(state.isAuthenticating || pinInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
    }

    private var magicInviteSection: some View {
        VStack(spacing: 12) {
            Button {
                Haptics.lightTap()
                showQRScanner = true
            } label: {
                Label("扫描家庭邀请二维码", systemImage: "qrcode.viewfinder")
                    .font(.body.weight(.semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 14)
            }
            .buttonStyle(.borderedProminent)
            .clipShape(Capsule())
            .disabled(state.isAuthenticating)

            Button {
                pasteAndRedeemMagic()
            } label: {
                Label("从剪贴板粘贴邀请链接", systemImage: "doc.on.clipboard")
                    .font(.subheadline.weight(.semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 12)
            }
            .buttonStyle(.bordered)
            .clipShape(Capsule())
            .disabled(state.isAuthenticating)

            Divider()
                .padding(.vertical, 2)

            HStack(spacing: 8) {
                TextField("或粘贴邀请链接 / Token", text: $magicInput)
                    .font(.subheadline)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .submitLabel(.go)
                    .focused($focusedField, equals: .magic)
                    .onSubmit {
                        submitMagic()
                    }

                if !magicInput.isEmpty {
                    Button {
                        submitMagic()
                    } label: {
                        Text("登录")
                            .font(.subheadline.weight(.bold))
                            .padding(.horizontal, 12)
                            .padding(.vertical, 6)
                            .background(Color.accentColor, in: Capsule())
                            .foregroundStyle(.white)
                    }
                    .buttonStyle(.plain)
                    .disabled(state.isAuthenticating)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 11)
            .background(Color(.tertiarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
    }

    private func submitPIN() {
        focusedField = nil
        let value = pinInput
        Task {
            await state.loginWithPIN(value)
            if state.authState.sessionInfo != nil {
                pinInput = ""
            }
        }
    }

    private func submitMagic() {
        focusedField = nil
        let value = magicInput
        Task {
            let ok = await state.loginWithMagicInput(value)
            if ok {
                magicInput = ""
            }
        }
    }

    private func pasteAndRedeemMagic() {
        Haptics.lightTap()
        guard let pasted = UIPasteboard.general.string?.trimmingCharacters(in: .whitespacesAndNewlines),
              !pasted.isEmpty else {
            state.showToast("剪贴板暂无文本，请先复制家庭邀请链接", style: .warning)
            return
        }
        magicInput = pasted
        submitMagic()
    }
}
