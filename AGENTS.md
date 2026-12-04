# Xiaobai Family iOS OTA — Project Instructions

- This repository is a self-hosted, multi-app private iOS OTA distribution stack (`itms-services://`), including the FastAPI backend, mobile PWA portal, native SwiftUI store app (`XiaobaiStore`), headless macOS build/sign/audit CLI (`xb-ota`), zero-dependency in-app update SDK (`FamilyOTAUpdater`), notification dispatcher, and lifecycle watchdog.
- **NEVER commit secrets or signing artifacts** (passwords, PINs, API tokens, HMAC secrets, `.p12`, `.p8`, `.ipa`, `.xcarchive`, `.mobileprovision`, `.env`, or `.local/`). Keep all runtime credentials in `.local/` (`chmod 600`, gitignored).
- Follow `ARCHITECTURE_SPEC.md` as the interface contract across all modules.
- Preserve save-data safety invariants: never drift `bundle_id` or `team_id` for an existing app, keep `CFBundleVersion` strictly monotonic, embed On-Demand Resources (`embedOnDemandResourcesAssetPacksInBundle = true`) for ODR apps, and validate changes with `canary-app/` before rolling out to production apps.
- Keep Docker/backend SQLite writes single-worker (`--workers 1`) unless migrating from SQLite to an external multi-writer database.
- Run automated tests before submitting changes:
  - Python: `uv run --with-requirements server/requirements-dev.txt pytest -q server/tests` and `python3 -m unittest discover -s cli/tests -q && python3 -m unittest discover -s notify/tests -q && python3 -m unittest discover -s ops/tests -q`
  - Swift: `swift test --package-path ios-sdk/FamilyOTAUpdater` and `swift test --package-path store-app/StoreCore`
