import CoreImage.CIFilterBuiltins
import StoreCore
import SwiftUI
import UIKit

/// Native offline QR code generator (`CoreImage.CIQRCodeGenerator`) for sharing Xiaobai OTA portal channels.
public struct QRShareSheet: View {
    public enum ShareTarget: String, CaseIterable, Identifiable {
        case ipv6 = "5G IPv6 直连"
        case frp = "外网通用 FRP"

        public var id: String { rawValue }

        public var urlString: String {
            switch self {
            case .ipv6: return "https://ota.example.com:20000/"
            case .frp: return "https://openota.example.com/"
            }
        }

        public var url: URL {
            URL(string: urlString)!
        }

        public var caption: String {
            switch self {
            case .ipv6: return "高速 5G / 家庭宽带 IPv6 直连，下载大型应用极速流畅"
            case .frp: return "兼容所有外出 Wi-Fi 与纯 IPv4 网络环境，全场景可达"
            }
        }
    }

    @State private var selectedTarget: ShareTarget = .ipv6
    @State private var copiedRecently: Bool = false
    @Environment(\.dismiss) private var dismiss

    private let context = CIContext()

    public init() {}

    public var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 20) {
                    Picker("分享通道", selection: $selectedTarget) {
                        ForEach(ShareTarget.allCases) { target in
                            Text(target.rawValue).tag(target)
                        }
                    }
                    .pickerStyle(.segmented)
                    .onChange(of: selectedTarget) { _, _ in
                        Haptics.selection()
                        copiedRecently = false
                    }

                    // Crisp QR Frame
                    VStack(spacing: 14) {
                        if let qrImage = generateQRCode(from: selectedTarget.urlString) {
                            Image(uiImage: qrImage)
                                .interpolation(.none)
                                .resizable()
                                .scaledToFit()
                                .frame(width: 224, height: 224)
                                .padding(16)
                                .background(Color.white, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
                                .shadow(color: Color.black.opacity(0.08), radius: 12, x: 0, y: 6)
                        } else {
                            ProgressView()
                                .frame(width: 224, height: 224)
                        }

                        VStack(spacing: 4) {
                            Text(selectedTarget.urlString)
                                .font(.footnote.monospaced().weight(.semibold))
                                .foregroundStyle(.primary)
                                .textSelection(.enabled)

                            Text(selectedTarget.caption)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .multilineTextAlignment(.center)
                        }
                    }
                    .padding(20)
                    .frame(maxWidth: .infinity)
                    .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 24, style: .continuous))

                    VStack(spacing: 10) {
                        Button {
                            UIPasteboard.general.string = selectedTarget.urlString
                            Haptics.success()
                            copiedRecently = true
                        } label: {
                            Label(
                                copiedRecently ? "已复制门户链接" : "复制门户链接",
                                systemImage: copiedRecently ? "checkmark" : "doc.on.doc"
                            )
                            .font(.body.weight(.semibold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 13)
                        }
                        .buttonStyle(.borderedProminent)
                        .clipShape(Capsule())

                        ShareLink(item: selectedTarget.url, subject: Text("小白商店家庭应用中心")) {
                            Label("系统分享给家人", systemImage: "square.and.arrow.up")
                                .font(.body.weight(.semibold))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 12)
                        }
                        .buttonStyle(.bordered)
                        .clipShape(Capsule())
                    }
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 16)
            }
            .background(Color(.systemGroupedBackground))
            .navigationTitle("门户访问二维码")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                        .fontWeight(.semibold)
                }
            }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
    }

    private func generateQRCode(from string: String) -> UIImage? {
        let filter = CIFilter.qrCodeGenerator()
        filter.message = Data(string.utf8)
        filter.correctionLevel = "M"
        guard let outputImage = filter.outputImage else { return nil }
        let scaled = outputImage.transformed(by: CGAffineTransform(scaleX: 12, y: 12))
        guard let cgImage = context.createCGImage(scaled, from: scaled.extent) else { return nil }
        return UIImage(cgImage: cgImage)
    }
}
