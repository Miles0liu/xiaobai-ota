#!/usr/bin/env swift
import AppKit
import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

let size = 1024
let width = CGFloat(size)
let height = CGFloat(size)

let outputPath: String
if CommandLine.arguments.count > 1 {
    outputPath = CommandLine.arguments[1]
} else {
    outputPath = "XiaobaiStore/Assets.xcassets/AppIcon.appiconset/AppIcon.png"
}

let colorSpace = CGColorSpace(name: CGColorSpace.sRGB)!
let bitmapInfo = CGBitmapInfo(rawValue: CGImageAlphaInfo.noneSkipLast.rawValue)

guard let ctx = CGContext(
    data: nil,
    width: size,
    height: size,
    bitsPerComponent: 8,
    bytesPerRow: 0,
    space: colorSpace,
    bitmapInfo: bitmapInfo.rawValue
) else {
    fputs("Failed to create CGContext\n", stderr)
    exit(1)
}

ctx.setAllowsAntialiasing(true)
ctx.setShouldAntialias(true)
ctx.interpolationQuality = .high

func rgba(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat = 1.0) -> CGColor {
    CGColor(colorSpace: colorSpace, components: [r / 255.0, g / 255.0, b / 255.0, a])!
}

// 1. Vibrant Apple Sapphire -> Indigo diagonal gradient backdrop (fully opaque)
let bgColors = [
    rgba(64, 178, 255),   // luminous sky sapphire (top-left)
    rgba(24, 118, 252),   // signature Apple App Store blue (center)
    rgba(30, 62, 214),    // rich royal indigo (bottom-right)
] as CFArray
let bgLocations: [CGFloat] = [0.0, 0.52, 1.0]
let bgGradient = CGGradient(colorsSpace: colorSpace, colors: bgColors, locations: bgLocations)!

ctx.drawLinearGradient(
    bgGradient,
    start: CGPoint(x: width * 0.12, y: height * 0.95),
    end: CGPoint(x: width * 0.88, y: height * 0.05),
    options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
)

// 2. Soft luminous ambient glow behind the central emblem (depth & dimension)
let glowColors = [
    rgba(190, 236, 255, 0.36),
    rgba(120, 200, 255, 0.12),
    rgba(30, 80, 230, 0.0),
] as CFArray
let glowGradient = CGGradient(colorsSpace: colorSpace, colors: glowColors, locations: [0.0, 0.48, 1.0])!
ctx.drawRadialGradient(
    glowGradient,
    startCenter: CGPoint(x: width * 0.46, y: height * 0.66),
    startRadius: 0,
    endCenter: CGPoint(x: width * 0.50, y: height * 0.54),
    endRadius: width * 0.56,
    options: [.drawsAfterEndLocation]
)

// Subtle bottom vignette for crisp contrast
let vignetteColors = [
    rgba(10, 24, 110, 0.0),
    rgba(10, 24, 110, 0.28),
] as CFArray
let vignette = CGGradient(colorsSpace: colorSpace, colors: vignetteColors, locations: [0.0, 1.0])!
ctx.drawLinearGradient(
    vignette,
    start: CGPoint(x: width * 0.5, y: height * 0.42),
    end: CGPoint(x: width * 0.5, y: 0),
    options: []
)

// 3. Draw graceful store-bag arch handle (behind/above bag top with subtle elevation shadow)
ctx.saveGState()
let handlePath = CGMutablePath()
let handleRadius: CGFloat = 122
let handleCenterY: CGFloat = 696
handlePath.addArc(
    center: CGPoint(x: width * 0.5, y: handleCenterY),
    radius: handleRadius,
    startAngle: 0,
    endAngle: .pi,
    clockwise: false
)
handlePath.move(to: CGPoint(x: width * 0.5 - handleRadius, y: handleCenterY))
handlePath.addLine(to: CGPoint(x: width * 0.5 - handleRadius, y: 612))
handlePath.move(to: CGPoint(x: width * 0.5 + handleRadius, y: handleCenterY))
handlePath.addLine(to: CGPoint(x: width * 0.5 + handleRadius, y: 612))

ctx.setShadow(offset: CGSize(width: 0, height: -14), blur: 32, color: rgba(8, 28, 120, 0.32))
ctx.setStrokeColor(rgba(255, 255, 255, 0.96))
ctx.setLineWidth(44)
ctx.setLineCap(.round)
ctx.setLineJoin(.round)
ctx.addPath(handlePath)
ctx.strokePath()
ctx.restoreGState()

// 4. Main sculpted rounded store-bag body
let bagRect = CGRect(x: 196, y: 164, width: 632, height: 486)
let bagPath = CGPath(roundedRect: bagRect, cornerWidth: 112, cornerHeight: 112, transform: nil)

ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -24), blur: 50, color: rgba(8, 24, 112, 0.38))
ctx.addPath(bagPath)
ctx.setFillColor(rgba(255, 255, 255, 1.0))
ctx.fillPath()
ctx.restoreGState()

// Pearl-white subtle vertical gradient inside the bag body
ctx.saveGState()
ctx.addPath(bagPath)
ctx.clip()
let bagFillColors = [
    rgba(255, 255, 255, 1.0),
    rgba(243, 248, 255, 1.0),
    rgba(227, 239, 255, 1.0),
] as CFArray
let bagFillGradient = CGGradient(colorsSpace: colorSpace, colors: bagFillColors, locations: [0.0, 0.62, 1.0])!
ctx.drawLinearGradient(
    bagFillGradient,
    start: CGPoint(x: width * 0.5, y: bagRect.maxY),
    end: CGPoint(x: width * 0.5, y: bagRect.minY),
    options: []
)

// Subtle crisp top highlight rim inside bag
ctx.setStrokeColor(rgba(255, 255, 255, 0.92))
ctx.setLineWidth(6)
ctx.addPath(bagPath)
ctx.strokePath()
ctx.restoreGState()

// Subtle handle anchor dots on bag top
let rivetRadius: CGFloat = 15
for xPos in [width * 0.5 - handleRadius, width * 0.5 + handleRadius] {
    let dotRect = CGRect(x: xPos - rivetRadius, y: 598 - rivetRadius, width: rivetRadius * 2, height: rivetRadius * 2)
    ctx.setFillColor(rgba(26, 108, 242, 0.20))
    ctx.fillEllipse(in: dotRect)
}

// 5. Crisp 2×2 Rounded App-Grid Emblem centered in the bag body
let tileSize: CGFloat = 128
let tileGap: CGFloat = 34
let gridWidth = tileSize * 2 + tileGap
let gridOriginX = (width - gridWidth) * 0.5
let gridOriginY: CGFloat = 236

let tiles: [(row: Int, col: Int, topColor: CGColor, bottomColor: CGColor, isSparkle: Bool)] = [
    (1, 0, rgba(56, 168, 255), rgba(20, 104, 245), false), // top-left: sky blue
    (1, 1, rgba(94, 130, 255), rgba(62, 68, 232), true),  // top-right: indigo sparkle featured app!
    (0, 0, rgba(36, 198, 224), rgba(16, 136, 224), false),// bottom-left: crisp cyan-sapphire
    (0, 1, rgba(44, 140, 255), rgba(24, 82, 228), false), // bottom-right: deep sapphire
]

for tile in tiles {
    let tx = gridOriginX + CGFloat(tile.col) * (tileSize + tileGap)
    let ty = gridOriginY + CGFloat(tile.row) * (tileSize + tileGap)
    let rect = CGRect(x: tx, y: ty, width: tileSize, height: tileSize)
    let path = CGPath(roundedRect: rect, cornerWidth: 30, cornerHeight: 30, transform: nil)

    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -6), blur: 14, color: rgba(20, 72, 200, 0.22))
    ctx.addPath(path)
    ctx.setFillColor(tile.bottomColor)
    ctx.fillPath()
    ctx.restoreGState()

    ctx.saveGState()
    ctx.addPath(path)
    ctx.clip()
    let grad = CGGradient(colorsSpace: colorSpace, colors: [tile.topColor, tile.bottomColor] as CFArray, locations: [0.0, 1.0])!
    ctx.drawLinearGradient(
        grad,
        start: CGPoint(x: rect.minX, y: rect.maxY),
        end: CGPoint(x: rect.maxX, y: rect.minY),
        options: []
    )

    if tile.isSparkle {
        // Draw crisp luminous 4-point star inside the featured top-right app tile
        let cx = rect.midX
        let cy = rect.midY
        let outerR: CGFloat = 34
        let innerR: CGFloat = 11
        let star = CGMutablePath()
        for i in 0..<8 {
            let angle = CGFloat(i) * (.pi / 4.0) + (.pi / 2.0)
            let r = (i % 2 == 0) ? outerR : innerR
            let pt = CGPoint(x: cx + cos(angle) * r, y: cy + sin(angle) * r)
            if i == 0 { star.move(to: pt) } else { star.addLine(to: pt) }
        }
        star.closeSubpath()
        ctx.addPath(star)
        ctx.setFillColor(rgba(255, 255, 255, 0.96))
        ctx.fillPath()
    } else {
        // Subtle glossy inner highlight arc on non-sparkle tiles
        let glossRect = CGRect(x: rect.minX - 10, y: rect.midY + 12, width: rect.width + 20, height: rect.height * 0.65)
        ctx.setFillColor(rgba(255, 255, 255, 0.14))
        ctx.fillEllipse(in: glossRect)
    }
    ctx.restoreGState()
}

guard let cgImage = ctx.makeImage() else {
    fputs("Failed to render CGImage\n", stderr)
    exit(1)
}

let outURL = URL(fileURLWithPath: outputPath)
try FileManager.default.createDirectory(at: outURL.deletingLastPathComponent(), withIntermediateDirectories: true)

guard let destination = CGImageDestinationCreateWithURL(outURL as CFURL, UTType.png.identifier as CFString, 1, nil) else {
    fputs("Failed to create PNG destination at \(outputPath)\n", stderr)
    exit(1)
}

CGImageDestinationAddImage(destination, cgImage, nil)
guard CGImageDestinationFinalize(destination) else {
    fputs("Failed to finalize PNG at \(outputPath)\n", stderr)
    exit(1)
}

print("Generated opaque \(size)x\(size) AppIcon at \(outputPath)")
