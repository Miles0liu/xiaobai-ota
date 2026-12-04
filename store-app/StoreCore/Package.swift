// swift-tools-version: 6.0

import PackageDescription

let package = Package(
    name: "StoreCore",
    platforms: [
        .iOS(.v17),
        .macOS(.v14),
    ],
    products: [
        .library(
            name: "StoreCore",
            targets: ["StoreCore"]
        ),
    ],
    targets: [
        .target(
            name: "StoreCore"
        ),
        .testTarget(
            name: "StoreCoreTests",
            dependencies: ["StoreCore"]
        ),
    ]
)
