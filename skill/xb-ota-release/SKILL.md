---
name: xb-ota-release
description: Headless iOS build, code-sign, save-safety audit, onboarding (multi-app Xiaobai Store matrix), publish, and rollback workflow via Xiaobai Family OTA (`xb-ota`) for remote AI Agents.
---

# Xiaobai Family iOS OTA — AI Agent Release & Onboarding Skill (`xb-ota`)

Use this skill whenever asked to build, onboard, verify, publish, or roll back an iOS app to your self-hosted Family OTA server (`ota.example.com` / `openota.example.com`) and native **Xiaobai Store (`com.example.ota.store`)** from a headless shell on macOS.

## Absolute Red Lines

1. **NEVER read, print, echo, or commit secrets.**
   - `OTA_ADMIN_TOKEN`, `OTA_KEYCHAIN_PASSWORD`, `OTA_HMAC_SECRET`, `OTA_FAMILY_PIN`, `OTA_OWNER_PIN`, `.local/ota.env`, and `.local/*-client-token` are strictly local secrets (`chmod 600`).
   - Always pass credentials via `.local/ota.env` or environment variables—never inline secrets into commands, source files, plists, or chat logs.
2. **NEVER drift `bundle_id` or `team_id` for an existing app.**
   - Changing Bundle ID or Apple Team ID (`TEAMID1234`) breaks iOS app sandbox container ownership and wipes user save data (such as `Documents/profile.json`).
   - Never pass `--allow-destructive-override` unless explicitly instructed by the owner in writing.
3. **NEVER bypass the post-build IPA Save-Safety Auditor.**
   - `xb-ota release` refuses to upload if Bundle ID, Team ID, `application-identifier`, `codesign`, provisioning profile expiry, monotonic build number, or required family UDIDs fail verification.
4. **NEVER modify production app code or save data without explicit user scope.**
   - For infrastructure verification, test against `canary` (`com.example.ota.canary`) first.
   - Before first-time OTA migration of a save-bearing app, take a read-only `devicectl device copy from` cold backup of its `Documents/` saves to `.local/`.
5. **Respect Family Store Cleanliness (`audience`).**
   - Set `audience = "family"` ONLY for finished apps meant for family/member devices.
   - Set `audience = "owner_only"` for personal tools, dev builds, or test harnesses (like `canary`) so the family store stays clean and uncluttered.

---

## Environment Configuration

- **CLI Entrypoint**: `./cli/xb-ota` (pure Python 3 stdlib; auto-sets `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer` when `xcode-select` points to CommandLineTools).
- **Direct `xcodebuild` / `devicectl` invocations**: Always prefix with `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer`.
- **Self-Hosted OTA Server**:
  - LAN / Tailscale Admin & Upload: configure `OTA_SERVER_URL` in `.local/ota.env` (e.g. `http://192.168.1.100:18820,http://100.64.0.10:18820`; default max IPA size up to **2 GiB**).
  - Public Dual-Channel Download (cookie-less `itunesstored` + native Store auto-failover):
    - 5G IPv6 Direct: `https://ota.example.com:20000`
    - Universal IPv4 HTTPS: `https://openota.example.com`
  - Public `/api/v1/admin/*` and `/api/v1/publish` are strictly blocked (`403`) at both edge proxy and app layers.
- **Local App Matrix**: `.local/apps.json` (copied from `cli/apps.example.json`, `chmod 600`).

Always pass `--json` when invoking `xb-ota` from an AI Agent so output is deterministic and machine-parseable.

---

## Standard Release Workflow (Existing App)

### Step 1: Preflight Health Check (`doctor`)

```bash
./cli/xb-ota doctor --json
```

Check:
- `ok == true`, `valid_signing_identity_count >= 1`, `server.reachable == true`.
- Report any cert/profile warning (`< 30` days remaining) to the owner.

### Step 2: Optional Dry-Run Plan (`--dry-run`)

```bash
./cli/xb-ota release <slug> --notes "<changelog>" --dry-run --json
```

Verify `target_build > server_max_build`, locked `bundle_id`/`team_id`, and `export_options.embedOnDemandResourcesAssetPacksInBundle == true`.

### Step 3: Headless Build, Sign, Save-Safety Audit, and Publish (`release`)

```bash
./cli/xb-ota release <slug> \
  --notes "<concise user-facing changelog>" \
  --json
```

Common examples:
- Release an app: `./cli/xb-ota release mygame --notes "优化核心玩法与加载速度" --json`
- Self-update the native store: `./cli/xb-ota release store --notes "新增商店分组优化" --json`

Optional flags:
- `--version X.Y.Z`: override `MARKETING_VERSION`.
- `--build N`: explicit integer build (must exceed `server_max_build`; omit to auto-increment `max(local, server) + 1`).
- `--channel stable|beta`: default `stable`.
- `--method debugging|release-testing`: default `debugging` (paid `Apple Development` cert, 1-year validity, matches existing Xcode/`devicectl` installs for zero save-loss overwrite).
- `--export-only <dir>`: local signed build + audit without uploading or mutating `project.pbxproj`.
- `--no-sync-project`: publish without writing `CURRENT_PROJECT_VERSION` back to `project.pbxproj`.

### Step 4: Inspect Structured JSON Output

On `exit 0` (`"ok": true`), report:
- `slug`, `version`, `build_number`, `ipa_sha256`, `ipa_size_bytes`
- `audit_summary` (`signing_identity`, `profile_expires_at`, `provisioned_device_count`, `checks_passed`/`checks_total`)
- `release` (`release_id`, `notified.result.telegram.sent`)

Once published to the OTA server, **Mac can sleep immediately**—distribution is served 24×7 by your server, the native store shows the update badge automatically, and apps with `FamilyOTAUpdater` prompt in-app on launch.

---

## Onboarding a New App (Multi-App Matrix)

Follow `docs/ONBOARD_NEW_APP.md` and these steps:

1. **Register on Server & `.local/apps.json`** (via LAN/Tailscale `POST <OTA_SERVER_URL>/api/v1/admin/apps` with `Authorization: Bearer <OTA_ADMIN_TOKEN>` + update `.local/apps.json` `0600`):
   - Set **Store Metadata** for clean organization in **Xiaobai Store**:
     - `category`: `"game" | "media" | "productivity" | "utility" | "life" | "other"`
     - `subtitle`: concise tagline (max 160 chars)
     - `audience`: `"family"` (visible to members) or `"owner_only"` (owner only)
     - `url_scheme`: optional custom scheme (e.g. `"mymusic"`, never system schemes like `http`/`tel`/`itms-services`) so the Store can offer an "Open" button
     - `featured`: `true` / `false` (hero spotlight card)
   - Save returned read-only `client_token` strictly to `.local/<slug>-client-token` (`chmod 600`).
2. **Optional In-App Auto-Update (`FamilyOTAUpdater`)**:
   - Link local Swift Package `ios-sdk/FamilyOTAUpdater` (iOS 16+, zero external deps, supports SwiftUI `.otaUpdateAlert(updater:)` and UIKit/SpriteKit `OTAUpdatePresenter`).
   - Add `OTAClientToken = $(OTA_CLIENT_TOKEN)` and `LSApplicationQueriesSchemes = [itms-services]` to `Info.plist`, and set `OTA_CLIENT_TOKEN = "";` in `project.pbxproj`.
   - **Xcode 16+ `PBXFileSystemSynchronizedRootGroup` gotcha**: If the project uses `GENERATE_INFOPLIST_FILE = YES` + synchronized root groups, place the partial `App-Info.plist` **outside** the synchronized folder to avoid duplicate `Info.plist` build errors.
3. **First Release**: Run `./cli/xb-ota release <slug> --notes "Initial OTA release" --json`.

---

## Offline IPA Audit (`verify-ipa`) & Emergency Rollback (`rollback`)

- **Audit any `.ipa` offline**:
  ```bash
  ./cli/xb-ota verify-ipa /path/to/app.ipa \
    --expected-bundle-id <bundle_id> --expected-team-id TEAMID1234 \
    --require-udid 00008150-0000000000000001 --require-udid 00008150-0000000000000002 \
    --min-build 1 --expected-method debugging --json
  ```
- **Instant non-destructive server rollback**:
  ```bash
  ./cli/xb-ota rollback <slug> --to-build <N> --json
  ```
- **Lifecycle Health Check & Server Report**:
  ```bash
  python3 ./ops/xb-ota-doctor.py \
    --check-apps-config ./.local/apps.json --include-internal-tls --report-to-server --json
  ```

---

## Common Error Codes & Remediation

| Error Code | Meaning | Agent Action |
|---|---|---|
| `PREFLIGHT_ERROR` | Keychain locked/missing or no valid cert for `team_id` + `method`. | Run `xb-ota doctor --json` and report status to owner. |
| `BUILD_VERSION_ERROR` | Requested `--build` regresses below server/local build. | Omit `--build` to auto-increment `max(local, server) + 1`. |
| `XCODE_BUILD_ERROR` | `xcodebuild archive` or `-exportArchive` failed. | Inspect `error.details.log_tail` and `.local/logs/<slug>-b<N>-*.log`; confirm `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer`. |
| `IPA_AUDIT_ERROR` | Post-build Save-Safety Auditor rejected `.ipa` (missing UDID, wrong Bundle/Team ID, expired profile). | Upload aborted safely. Inspect `error.details.failed_checks`, fix, rebuild. |
| `SERVER_UNREACHABLE` | Configured LAN & Tailscale server URLs unreachable. | Check OTA container and Tailscale; optionally use `--export-only`. |
| `SERVER_HTTP_409` | Server rejected version regression or locked identity conflict. | Query `xb-ota apps list --remote --json`; never force identity drift. |
| `MISSING_ADMIN_TOKEN` | `OTA_ADMIN_TOKEN` missing from env and `.local/ota.env`. | Ask owner to verify `.local/ota.env` (`chmod 600`). |
