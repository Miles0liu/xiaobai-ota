import SwiftUI

/// Calm, reassuring Apple-native 3-step guide shown immediately after handing off `itms-services://` to iOS.
public struct InstallGuideSheet: View {
    public let context: InstallGuideContext
    public let onRetry: () -> Void
    @Environment(\.dismiss) private var dismiss

    public init(context: InstallGuideContext, onRetry: @escaping () -> Void) {
        self.context = context
        self.onRetry = onRetry
    }

    public var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 22) {
                    // Header Icon & Title
                    VStack(spacing: 10) {
                        ZStack {
                            Circle()
                                .fill(Color.accentColor.opacity(0.14))
                                .frame(width: 68, height: 68)
                            Image(systemName: "arrow.down.app.fill")
                                .font(.system(size: 32, weight: .semibold))
                                .foregroundStyle(Color.accentColor)
                        }

                        Text(context.isUpdate ? "正在准备更新" : "正在准备安装")
                            .font(.title2.bold())

                        Text("\(context.appName) · v\(context.version) (Build \(context.buildNumber))")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    }
                    .padding(.top, 8)

                    // Auto-synced Build + Save-Safety Trust Pill
                    HStack(spacing: 8) {
                        Image(systemName: "checkmark.shield.fill")
                            .foregroundStyle(.green)
                        Text("原位覆盖安装 · 本地数据与存档自动保留")
                            .font(.footnote.weight(.semibold))
                            .foregroundStyle(.primary)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .frame(maxWidth: .infinity)
                    .background(Color.green.opacity(0.11), in: RoundedRectangle(cornerRadius: 14, style: .continuous))

                    // Calm 3-Step Guide
                    VStack(alignment: .leading, spacing: 16) {
                        stepRow(
                            number: "1",
                            title: "轻点系统弹窗中的「安装」",
                            subtitle: "iOS 会弹出官方安全确认提示，确认后即刻开始后台拉取。"
                        )
                        stepRow(
                            number: "2",
                            title: "返回主屏幕查看下载进度",
                            subtitle: "正通过「\(context.channelName)」高速传输，大体积应用请稍候片刻。"
                        )
                        stepRow(
                            number: "3",
                            title: "安装记录已自动同步",
                            subtitle: "已标记为已安装 Build \(context.buildNumber)，后续新版本将自动提醒更新。"
                        )
                    }
                    .padding(18)
                    .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 18, style: .continuous))

                    // Actions
                    VStack(spacing: 10) {
                        Button {
                            onRetry()
                        } label: {
                            Label("重新唤起系统安装弹窗", systemImage: "arrow.clockwise")
                                .font(.body.weight(.semibold))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 14)
                        }
                        .buttonStyle(.borderedProminent)
                        .clipShape(Capsule())

                        Button {
                            dismiss()
                        } label: {
                            Text("我知道了")
                                .font(.body.weight(.medium))
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 12)
                        }
                        .buttonStyle(.bordered)
                        .clipShape(Capsule())
                    }
                }
                .padding(.horizontal, 20)
                .padding(.bottom, 24)
            }
            .background(Color(.systemGroupedBackground))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                        .fontWeight(.semibold)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }

    private func stepRow(number: String, title: String, subtitle: String) -> some View {
        HStack(alignment: .top, spacing: 14) {
            Text(number)
                .font(.footnote.bold())
                .foregroundStyle(.white)
                .frame(width: 24, height: 24)
                .background(Color.accentColor, in: Circle())

            VStack(alignment: .leading, spacing: 3) {
                Text(title)
                    .font(.subheadline.weight(.semibold))
                Text(subtitle)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}
