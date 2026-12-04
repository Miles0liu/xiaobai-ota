import AVFoundation
import SwiftUI
import UIKit

/// Native `AVCaptureSession` QR scanner sheet for redeeming family invite QR codes seamlessly.
public struct QRScannerSheet: View {
    public let onScanned: (String) -> Void
    @Environment(\.dismiss) private var dismiss

    @State private var authorizationStatus: AVAuthorizationStatus = AVCaptureDevice.authorizationStatus(for: .video)
    @State private var isTorchOn: Bool = false
    @State private var cameraUnavailable: Bool = false

    public init(onScanned: @escaping (String) -> Void) {
        self.onScanned = onScanned
    }

    public var body: some View {
        NavigationStack {
            ZStack {
                Color.black.ignoresSafeArea()

                switch authorizationStatus {
                case .authorized:
                    if cameraUnavailable {
                        cameraUnavailableView
                    } else {
                        QRScannerCameraPreview(
                            isTorchOn: isTorchOn,
                            onUnavailable: { cameraUnavailable = true },
                            onCodeDetected: { rawValue in
                                Haptics.success()
                                onScanned(rawValue)
                                dismiss()
                            }
                        )
                        .ignoresSafeArea()

                        viewfinderOverlay
                    }

                case .notDetermined:
                    ProgressView("正在请求相机权限…")
                        .tint(.white)
                        .foregroundStyle(.white)

                case .denied, .restricted:
                    permissionDeniedView

                @unknown default:
                    permissionDeniedView
                }
            }
            .navigationTitle("扫描家庭邀请二维码")
            .navigationBarTitleDisplayMode(.inline)
            .toolbarColorScheme(.dark, for: .navigationBar)
            .toolbarBackground(.visible, for: .navigationBar)
            .toolbarBackground(Color.black.opacity(0.65), for: .navigationBar)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") { dismiss() }
                        .foregroundStyle(.white)
                }
                if authorizationStatus == .authorized && !cameraUnavailable {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button {
                            isTorchOn.toggle()
                            Haptics.lightTap()
                        } label: {
                            Image(systemName: isTorchOn ? "flashlight.on.fill" : "flashlight.off.fill")
                                .foregroundStyle(isTorchOn ? .yellow : .white)
                        }
                        .accessibilityLabel(isTorchOn ? "关闭手电筒" : "打开手电筒")
                    }
                }
            }
            .task {
                if authorizationStatus == .notDetermined {
                    let granted = await AVCaptureDevice.requestAccess(for: .video)
                    authorizationStatus = granted ? .authorized : .denied
                }
            }
        }
    }

    private var viewfinderOverlay: some View {
        VStack(spacing: 24) {
            Spacer()

            ZStack {
                RoundedRectangle(cornerRadius: 28, style: .continuous)
                    .strokeBorder(Color.white.opacity(0.9), lineWidth: 3)
                    .frame(width: 248, height: 248)
                    .shadow(color: Color.accentColor.opacity(0.5), radius: 14)

                Image(systemName: "qrcode.viewfinder")
                    .font(.system(size: 56, weight: .ultraLight))
                    .foregroundStyle(.white.opacity(0.28))
            }

            VStack(spacing: 6) {
                Text("将家庭邀请二维码放入框内")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.white)
                Text("支持扫码自动识别免密邀请链接")
                    .font(.caption)
                    .foregroundStyle(.white.opacity(0.75))
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 10)
            .background(.ultraThinMaterial, in: Capsule())

            Spacer()
        }
        .padding()
        .allowsHitTesting(false)
    }

    private var permissionDeniedView: some View {
        ContentUnavailableView {
            Label("无法使用相机", systemImage: "camera.fill")
                .foregroundStyle(.white)
        } description: {
            Text("请在系统设置中允许「小白商店」访问相机以扫描家庭邀请二维码，或返回直接粘贴邀请链接。")
                .foregroundStyle(.white.opacity(0.8))
        } actions: {
            Button("前往系统设置") {
                if let url = URL(string: UIApplication.openSettingsURLString) {
                    UIApplication.shared.open(url)
                }
            }
            .buttonStyle(.borderedProminent)
        }
        .padding()
    }

    private var cameraUnavailableView: some View {
        ContentUnavailableView {
            Label("当前设备相机不可用", systemImage: "video.slash.fill")
                .foregroundStyle(.white)
        } description: {
            Text("请返回登录页，使用「粘贴邀请链接」或输入访问码完成登录。")
                .foregroundStyle(.white.opacity(0.8))
        }
        .padding()
    }
}

// MARK: - UIKit AVCaptureSession Bridge

private struct QRScannerCameraPreview: UIViewControllerRepresentable {
    let isTorchOn: Bool
    let onUnavailable: () -> Void
    let onCodeDetected: (String) -> Void

    func makeUIViewController(context: Context) -> QRScannerViewController {
        let controller = QRScannerViewController()
        controller.onUnavailable = onUnavailable
        controller.onCodeDetected = onCodeDetected
        return controller
    }

    func updateUIViewController(_ uiViewController: QRScannerViewController, context: Context) {
        uiViewController.setTorch(enabled: isTorchOn)
    }
}

private final class CaptureSessionRunner: @unchecked Sendable {
    let session = AVCaptureSession()
    private let queue = DispatchQueue(label: "com.example.ota.store.qr.session")

    func startRunning() {
        queue.async { [self] in
            if !self.session.isRunning {
                self.session.startRunning()
            }
        }
    }

    func stopRunning() {
        queue.async { [self] in
            if self.session.isRunning {
                self.session.stopRunning()
            }
        }
    }
}

private final class QRScannerViewController: UIViewController, AVCaptureMetadataOutputObjectsDelegate {
    var onUnavailable: (() -> Void)?
    var onCodeDetected: ((String) -> Void)?

    private let runner = CaptureSessionRunner()
    private var previewLayer: AVCaptureVideoPreviewLayer?
    private var hasDetected = false
    private var isConfigured = false

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black
        configureCaptureSession()
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds
    }

    override func viewWillAppear(_ animated: Bool) {
        super.viewWillAppear(animated)
        hasDetected = false
        if isConfigured {
            runner.startRunning()
        }
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        setTorch(enabled: false)
        runner.stopRunning()
    }

    private func configureCaptureSession() {
        let captureSession = runner.session
        guard let videoDevice = AVCaptureDevice.default(for: .video),
              let videoInput = try? AVCaptureDeviceInput(device: videoDevice),
              captureSession.canAddInput(videoInput) else {
            DispatchQueue.main.async { [weak self] in
                self?.onUnavailable?()
            }
            return
        }

        captureSession.beginConfiguration()
        captureSession.addInput(videoInput)

        let metadataOutput = AVCaptureMetadataOutput()
        if captureSession.canAddOutput(metadataOutput) {
            captureSession.addOutput(metadataOutput)
            metadataOutput.setMetadataObjectsDelegate(self, queue: DispatchQueue.main)
            metadataOutput.metadataObjectTypes = [.qr]
        } else {
            captureSession.commitConfiguration()
            DispatchQueue.main.async { [weak self] in
                self?.onUnavailable?()
            }
            return
        }
        captureSession.commitConfiguration()

        let preview = AVCaptureVideoPreviewLayer(session: captureSession)
        preview.videoGravity = .resizeAspectFill
        preview.frame = view.bounds
        view.layer.addSublayer(preview)
        previewLayer = preview
        isConfigured = true

        runner.startRunning()
    }

    func setTorch(enabled: Bool) {
        guard let device = AVCaptureDevice.default(for: .video),
              device.hasTorch else { return }
        try? device.lockForConfiguration()
        device.torchMode = enabled ? .on : .off
        device.unlockForConfiguration()
    }

    nonisolated func metadataOutput(
        _ output: AVCaptureMetadataOutput,
        didOutput metadataObjects: [AVMetadataObject],
        from connection: AVCaptureConnection
    ) {
        guard let readable = metadataObjects.first as? AVMetadataMachineReadableCodeObject,
              let value = readable.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines),
              !value.isEmpty else {
            return
        }
        Task { @MainActor [weak self] in
            guard let self, !self.hasDetected else { return }
            self.hasDetected = true
            self.runner.stopRunning()
            self.onCodeDetected?(value)
        }
    }
}
