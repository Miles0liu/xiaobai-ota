import SwiftUI

struct ContentView: View {
    @ObservedObject var saveStore: SaveStore
    @ObservedObject var updater: CanaryOTAUpdater

    let identity: CanaryAppIdentity

    @State private var memoDraft: String = ""
    @State private var showResetConfirm: Bool = false

    private var variantAccent: Color {
        switch identity.buildNumber {
        case 1:
            return Color(red: 0.14, green: 0.45, blue: 0.86)
        case 2:
            return Color(red: 0.06, green: 0.58, blue: 0.42)
        default:
            return Color(red: 0.56, green: 0.28, blue: 0.80)
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 16) {
                    headerCard

                    if saveStore.upgradeVerified, let save = saveStore.save {
                        upgradeSuccessBanner(save: save)
                    }

                    otaUpdateCard

                    saveSimulatorCard
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
            }
            .background(Color(.systemGroupedBackground))
            .navigationTitle("金丝雀 OTA 验收测试")
            .navigationBarTitleDisplayMode(.inline)
            .onAppear {
                if memoDraft.isEmpty, let existing = saveStore.save?.memo {
                    memoDraft = existing
                }
            }
            .alert("确认清空测试存档？", isPresented: $showResetConfirm) {
                Button("取消", role: .cancel) {}
                Button("确认清空", role: .destructive) {
                    saveStore.resetSave()
                    memoDraft = ""
                }
            } message: {
                Text("仅用于重新开始一轮升级测试，将删除 Documents/canary-save.json 与 UserDefaults 标记。")
            }
        }
    }

    // MARK: - Header Card

    private var headerCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("金丝雀 OTA 验收测试")
                        .font(.title3.bold())
                        .foregroundStyle(.primary)

                    Text(identity.variantLabel)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 5)
                        .background(variantAccent, in: Capsule())
                }
                Spacer()
                VStack(alignment: .trailing, spacing: 2) {
                    Text("Build")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Text("#\(identity.buildNumber)")
                        .font(.system(size: 30, weight: .heavy, design: .rounded))
                        .foregroundStyle(variantAccent)
                }
            }

            Divider()

            VStack(spacing: 6) {
                infoRow(label: "版本号 (Version)", value: "v\(identity.version) (Build \(identity.rawBuild))")
                infoRow(label: "版本标签", value: identity.buildTag)
                infoRow(label: "Bundle ID", value: identity.bundleId, monospaced: true)
                infoRow(label: "Team ID", value: identity.teamId, monospaced: true)
            }
        }
        .padding(16)
        .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    // MARK: - Upgrade Verification Banner

    private func upgradeSuccessBanner(save: CanarySaveData) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: "checkmark.seal.fill")
                    .font(.title2)
                    .foregroundStyle(.white)
                Text("✅ 存档完好保留！原始存档创建于 Build \(save.createdInBuild)，当前 Build \(identity.buildNumber) 已完整读取（含 UserDefaults 与 Documents JSON）")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.white)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack(spacing: 12) {
                Label(
                    saveStore.userDefaultsMatched ? "UserDefaults 匹配" : "UserDefaults 未匹配",
                    systemImage: saveStore.userDefaultsMatched ? "checkmark.circle.fill" : "exclamationmark.triangle.fill"
                )
                .font(.caption.weight(.medium))
                .foregroundStyle(.white.opacity(0.95))

                Spacer()

                Text("经历版本：" + save.buildsSeen.map { "B\($0)" }.joined(separator: " → "))
                    .font(.caption.monospaced())
                    .foregroundStyle(.white.opacity(0.95))
            }
        }
        .padding(16)
        .background(
            LinearGradient(
                colors: [
                    Color(red: 0.04, green: 0.56, blue: 0.36),
                    Color(red: 0.07, green: 0.68, blue: 0.45)
                ],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            ),
            in: RoundedRectangle(cornerRadius: 16, style: .continuous)
        )
    }

    // MARK: - Live OTA Update Card

    private var otaUpdateCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("在线 OTA 更新检查", systemImage: "arrow.down.app.fill")
                    .font(.headline)
                Spacer()
                if updater.isChecking {
                    ProgressView()
                }
            }

            if let update = updater.availableUpdate, update.updateAvailable {
                VStack(alignment: .leading, spacing: 10) {
                    HStack {
                        Text("发现新版本 v\(update.latestVersion) (Build \(update.latestBuild))")
                            .font(.subheadline.bold())
                            .foregroundStyle(Color(red: 0.05, green: 0.48, blue: 0.34))
                        Spacer()
                        Text(update.formattedSize)
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                    }

                    if !update.releaseNotes.isEmpty {
                        Text(update.releaseNotes)
                            .font(.subheadline)
                            .foregroundStyle(.primary)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    Button {
                        Task {
                            await updater.startInstall(update)
                        }
                    } label: {
                        HStack {
                            Image(systemName: "arrow.triangle.2.circlepath.circle.fill")
                            Text("一键原地升级（存档保留）")
                                .fontWeight(.semibold)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(Color(red: 0.06, green: 0.58, blue: 0.42))
                }
                .padding(12)
                .background(Color.green.opacity(0.10), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            }

            Text(updater.statusMessage)
                .font(.footnote)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            if let endpoint = updater.activeEndpoint {
                Text("当前通道：\(endpoint)")
                    .font(.caption2.monospaced())
                    .foregroundStyle(.tertiary)
            }

            Button {
                Task {
                    await updater.checkForUpdates(manual: true)
                }
            } label: {
                HStack {
                    Image(systemName: "arrow.clockwise")
                    Text(updater.isChecking ? "检查中..." : "检查更新")
                        .fontWeight(.medium)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 8)
            }
            .buttonStyle(.bordered)
            .disabled(updater.isChecking)
        }
        .padding(16)
        .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    // MARK: - Save-Data Continuity Simulator Card

    private var saveSimulatorCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("本地存档连续性模拟器", systemImage: "externaldrive.fill.badge.checkmark")
                    .font(.headline)
                Spacer()
                if saveStore.save != nil {
                    Button("清空", role: .destructive) {
                        showResetConfirm = true
                    }
                    .font(.caption)
                }
            }

            if let save = saveStore.save {
                HStack(spacing: 12) {
                    metricTile(title: "当前关卡", value: "Lv.\(save.level)", tint: variantAccent)
                    metricTile(title: "金币余额", value: "\(save.coins)", tint: Color.orange)
                }

                VStack(spacing: 6) {
                    infoRow(label: "Save ID", value: String(save.saveId.prefix(13)) + "…", monospaced: true)
                    infoRow(label: "备注 (Memo)", value: save.memo)
                    infoRow(label: "创建于 Build", value: "Build \(save.createdInBuild)")
                    infoRow(label: "最后修改 Build", value: "Build \(save.lastModifiedInBuild)")
                    infoRow(label: "已读取 Build 轨迹", value: save.buildsSeen.map { "Build \($0)" }.joined(separator: ", "))
                    infoRow(label: "Documents JSON", value: saveStore.documentsFileExists ? "✅ 存在" : "❌ 缺失")
                    infoRow(label: "UserDefaults 标记", value: saveStore.userDefaultsMatched ? "✅ 一致" : "⚠️ 不一致")
                    infoRow(label: "更新时间", value: save.updatedAt, monospaced: true)
                }
            } else {
                Text("尚未创建测试存档。请先点击下方按钮写入一条存档，再执行 OTA 原地升级至 Build 2 验证存档不丢失。")
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            TextField("输入自定义存档备注（例如：家人的测试存档）", text: $memoDraft)
                .textFieldStyle(.roundedBorder)

            Button {
                saveStore.advanceProgress(memo: memoDraft)
                if let savedMemo = saveStore.save?.memo {
                    memoDraft = savedMemo
                }
            } label: {
                HStack {
                    Image(systemName: "plus.circle.fill")
                    Text("写入/更新测试存档 (+1 关 / +100 金币)")
                        .fontWeight(.semibold)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 12)
            }
            .buttonStyle(.borderedProminent)
            .tint(variantAccent)

            if let msg = saveStore.lastActionMessage {
                Text(msg)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            if let err = saveStore.lastError {
                Text(err)
                    .font(.caption)
                    .foregroundStyle(.red)
            }
        }
        .padding(16)
        .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private func metricTile(title: String, value: String, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.caption)
                .foregroundStyle(.secondary)
            Text(value)
                .font(.title2.bold())
                .foregroundStyle(tint)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(tint.opacity(0.09), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private func infoRow(label: String, value: String, monospaced: Bool = false) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer()
            Text(value)
                .font(monospaced ? .caption.monospaced() : .caption.weight(.medium))
                .foregroundStyle(.primary)
                .multilineTextAlignment(.trailing)
                .lineLimit(2)
        }
    }
}
