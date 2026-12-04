// swift-tools-version: 6.0

import PackageDescription

let package = Package(
    name: "FamilyOTAUpdater",
    platforms: [
        .iOS(.v16),
        .macOS(.v13),
    ],
    products: [
        .library(
            name: "FamilyOTAUpdater",
            targets: ["FamilyOTAUpdater"]
        ),
    ],
    targets: [
        .target(
            name: "FamilyOTAUpdater"
        ),
        .testTarget(
            name: "FamilyOTAUpdaterTests",
            dependencies: ["FamilyOTAUpdater"]
        ),
    ]
)
