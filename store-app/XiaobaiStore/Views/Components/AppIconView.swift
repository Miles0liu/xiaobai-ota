import StoreCore
import SwiftUI
import UIKit

/// Crisp Apple App Store squircle icon with instant memory fast-path, persistent disk cache,
/// smooth fade-in, continuous corner radius (`size * 0.225`), and a category-colored SF Symbol fallback.
public struct AppIconView: View {
    public let app: PortalApp
    public let size: CGFloat
    public var shadowRadius: CGFloat = 0

    @State private var loadedImage: UIImage?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    public init(app: PortalApp, size: CGFloat, shadowRadius: CGFloat = 0) {
        self.app = app
        self.size = size
        self.shadowRadius = shadowRadius
    }

    private var cornerRadius: CGFloat {
        size * 0.225
    }

    private var cacheKey: String {
        let releasePart = app.currentRelease?.releaseId ?? "default"
        return "\(app.slug)_\(releasePart)"
    }

    public var body: some View {
        let displayedImage = loadedImage ?? IconCache.shared.cachedMemoryImage(cacheKey: cacheKey)

        ZStack {
            if let uiImage = displayedImage {
                Image(uiImage: uiImage)
                    .resizable()
                    .interpolation(.high)
                    .scaledToFill()
                    .transition(reduceMotion ? .identity : .opacity)
            } else {
                fallbackEmblem
            }
        }
        .frame(width: size, height: size)
        .clipShape(RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.09), lineWidth: 0.75)
        )
        .shadow(
            color: shadowRadius > 0 ? Color.black.opacity(0.16) : .clear,
            radius: shadowRadius,
            x: 0,
            y: shadowRadius * 0.45
        )
        .task(id: cacheKey) {
            if let mem = IconCache.shared.cachedMemoryImage(cacheKey: cacheKey) {
                loadedImage = mem
                return
            }
            guard let url = app.currentRelease?.iconURL else {
                loadedImage = nil
                return
            }
            if let fetched = await IconCache.shared.image(for: url, cacheKey: cacheKey) {
                if reduceMotion {
                    loadedImage = fetched
                } else {
                    withAnimation(.easeOut(duration: 0.18)) {
                        loadedImage = fetched
                    }
                }
            }
        }
    }

    private var fallbackEmblem: some View {
        let tint = StoreTheme.accentColor(for: app.resolvedCategory)
        return ZStack {
            LinearGradient(
                colors: [tint.opacity(0.92), tint.opacity(0.68)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            Image(systemName: app.resolvedCategory.symbolName)
                .font(.system(size: size * 0.40, weight: .semibold))
                .foregroundStyle(.white.opacity(0.95))
        }
    }
}
