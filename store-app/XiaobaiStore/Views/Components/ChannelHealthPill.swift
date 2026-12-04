import StoreCore
import SwiftUI

/// Compact interactive channel status capsule (`家庭内网 · 9ms` / `5G 直连 · 32ms` / `外网通用`).
public struct ChannelHealthPill: View {
    public let activeChannel: OTAChannel?
    public let latencyMs: Int?
    public let isProbing: Bool
    public let onTap: () -> Void

    public init(
        activeChannel: OTAChannel?,
        latencyMs: Int?,
        isProbing: Bool,
        onTap: @escaping () -> Void
    ) {
        self.activeChannel = activeChannel
        self.latencyMs = latencyMs
        self.isProbing = isProbing
        self.onTap = onTap
    }

    public var body: some View {
        Button(action: onTap) {
            HStack(spacing: 6) {
                if isProbing {
                    ProgressView()
                        .controlSize(.mini)
                } else {
                    Circle()
                        .fill(StoreTheme.channelColor(activeChannel))
                        .frame(width: 7, height: 7)
                }

                Text(labelText)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 6)
            .background(.ultraThinMaterial, in: Capsule())
            .overlay(
                Capsule()
                    .strokeBorder(Color.primary.opacity(0.08), lineWidth: 0.75)
            )
        }
        .buttonStyle(.plain)
        .accessibilityLabel("网络通道状态：\(labelText)，点击重新测速")
    }

    private var labelText: String {
        if isProbing {
            return "正在优选通道…"
        }
        guard let channel = activeChannel else {
            return "通道测速"
        }
        if let latencyMs {
            return "\(channel.displayName) · \(latencyMs)ms"
        }
        return channel.displayName
    }
}
