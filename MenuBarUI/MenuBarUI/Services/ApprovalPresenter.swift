import AppKit
import Combine
import SwiftUI

/// Presents `ApprovalAlert` in a standalone floating window whenever a new
/// approval request arrives on the WebSocket. Lives for the full app lifetime
/// so approvals surface even while the menu-bar popover is closed.
///
/// #83: a card the daemon marked `reversible` (the action journal can undo
/// it) shows as a small panel in the top-right corner that does NOT activate
/// the app or take keyboard focus: the user clicks it, then Return approves
/// and Escape denies. Same timeout, same Deny; "Edit…" swaps it for the full
/// window. Every other card is a full window that takes the keyboard.
///
/// #152: no card activates the app. Activating it to show a card left
/// bot-inator in front of the user's app after the card was answered.
@MainActor
final class ApprovalPresenter {
    private var cancellables = Set<AnyCancellable>()
    private weak var ws: WebSocketManager?
    private var window: NSWindow?
    private var presentedId: String?
    private var codeWindow: NSWindow?
    private var presentedCodeId: String?
    /// NSWindow.delegate is weak; these keep the close handlers alive.
    private var windowDelegate: WindowCloseHandler?
    private var codeWindowDelegate: WindowCloseHandler?
    /// #117: the presented card's auto-approve countdown, if it has one.
    /// Stopped whenever the card closes, so it can never send a response
    /// for a card that is gone.
    private var countdown: AutoApproveCountdown?

    func attach(to ws: WebSocketManager) {
        self.ws = ws
        ws.$pendingApproval
            .sink { [weak self] pending in
                self?.handle(pending)
            }
            .store(in: &cancellables)
        ws.$pendingCodeApproval
            .sink { [weak self] pending in
                self?.handleCode(pending)
            }
            .store(in: &cancellables)
        // #130: a code card whose chat rewrite ended without a new card
        // (failed, or closed meanwhile) is closed by the daemon's
        // approval_resolved. Nothing is sent back.
        ws.$messages
            .sink { [weak self] messages in
                guard let self, let last = messages.last,
                      case .approvalResolved(_, _, let payload) = last,
                      payload.requestId == self.presentedCodeId else { return }
                self.closeCodeWindow()
            }
            .store(in: &cancellables)
    }

    private func handle(_ pending: (seq: Int, payload: ApprovalRequestPayload)?) {
        guard let pending else {
            closeWindow()
            return
        }
        if presentedId == pending.payload.requestId, window != nil { return }
        presentedId = pending.payload.requestId
        present(pending.payload)
    }

    private func handleCode(
        _ pending: (seq: Int, payload: CodeApprovalRequestPayload)?
    ) {
        guard let pending else {
            closeCodeWindow()
            return
        }
        if presentedCodeId == pending.payload.requestId, codeWindow != nil { return }
        presentedCodeId = pending.payload.requestId
        presentCode(pending.payload)
    }

    private func present(_ payload: ApprovalRequestPayload) {
        countdown?.stop()
        countdown = AutoApproveCountdown(seconds: payload.autoApproveSeconds) { [weak self] in
            guard let self, self.presentedId == payload.requestId else { return }
            self.ws?.sendApprovalResponse(
                requestId: payload.requestId, approved: true, userNote: nil,
                editedArgs: nil, autoApproved: true
            )
            self.closeWindow()
        }
        if CompactCard.applies(payload) {
            presentLight(payload)
        } else {
            presentFull(payload)
        }
    }

    /// #83: the light card. Nothing is sent on Edit: the same request moves
    /// to the full window, still pending.
    private func presentLight(_ payload: ApprovalRequestPayload) {
        dropWindow()

        let content = CompactApprovalCard(payload: payload, onDecision: { [weak self] approved in
            guard let self, self.presentedId == payload.requestId else { return }
            self.ws?.sendApprovalResponse(
                requestId: payload.requestId, approved: approved, userNote: nil, editedArgs: nil
            )
            self.closeWindow()
        }, onEdit: { [weak self] in
            guard let self, self.presentedId == payload.requestId else { return }
            self.countdown?.stop()
            self.presentFull(payload)
        }, onAlwaysAllow: { [weak self] in
            self?.sendAlwaysAllow(payload, note: nil, editedArgs: nil)
        }, countdown: countdown)

        let hosting = NSHostingController(rootView: content.appTextSize())
        hosting.sizingOptions = [.preferredContentSize]
        let panel = CardPanel(
            contentRect: NSRect(x: 0, y: 0, width: 380, height: 180),
            styleMask: [.titled, .closable, .fullSizeContentView, .nonactivatingPanel],
            backing: .buffered, defer: true
        )
        panel.contentViewController = hosting
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.standardWindowButton(.miniaturizeButton)?.isHidden = true
        panel.standardWindowButton(.zoomButton)?.isHidden = true
        panel.isMovableByWindowBackground = true
        panel.level = .floating
        panel.hidesOnDeactivate = false  // the app is never active for it
        panel.isReleasedWhenClosed = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        // The red X is a Deny, as on the full window (#15).
        let delegate = WindowCloseHandler { [weak self] in
            self?.userClosedApproval(requestId: payload.requestId)
        }
        panel.delegate = delegate
        self.windowDelegate = delegate
        self.window = panel

        Self.placeTopRight(panel)
        // No NSApp.activate, no makeKey: the front app keeps keyboard focus.
        panel.orderFrontRegardless()
        startCountdown(in: panel, stopOnKey: true)
    }

    /// #117: run the countdown, stopping it when the user reaches the card
    /// in ways SwiftUI can't report: the pointer moves over the window, or
    /// (light panel only, `stopOnKey`) the panel is clicked and becomes key.
    /// The full window is made key when shown, so key status means nothing
    /// there; typing and edits stop it from the view. A pointer already
    /// resting where the card appeared counts only once it moves.
    private func startCountdown(in window: NSWindow, stopOnKey: Bool) {
        guard let countdown else { return }
        let startMouse = NSEvent.mouseLocation
        countdown.probe = { [weak window] in
            guard let window, window.isVisible else { return false }
            let mouse = NSEvent.mouseLocation
            if mouse != startMouse, NSMouseInRect(mouse, window.frame, false) { return true }
            return stopOnKey && window.isKeyWindow
        }
        countdown.start()
    }

    private func sendAlwaysAllow(_ payload: ApprovalRequestPayload, note: String?,
                                 editedArgs: JSONValue?) {
        guard presentedId == payload.requestId else { return }
        countdown?.stop()
        ws?.sendApprovalResponse(
            requestId: payload.requestId, approved: true, userNote: note,
            editedArgs: editedArgs, alwaysAllow: true
        )
        closeWindow()
    }

    /// Top-right of the screen with the mouse, under the menu bar.
    private static func placeTopRight(_ panel: NSPanel) {
        let mouse = NSEvent.mouseLocation
        let screen = NSScreen.screens.first { NSMouseInRect(mouse, $0.frame, false) } ?? NSScreen.main
        guard let frame = screen?.visibleFrame else { panel.center(); return }
        panel.layoutIfNeeded()
        let size = panel.frame.size
        panel.setFrameTopLeftPoint(NSPoint(x: frame.maxX - size.width - 16, y: frame.maxY - 12))
    }

    /// #152: a full card's window. A non-activating panel takes the keyboard
    /// while the user's app stays frontmost, so closing it gives the keyboard
    /// back to that app.
    private static func makeCardPanel(_ hosting: NSViewController, title: String,
                                      styleMask: NSWindow.StyleMask) -> NSPanel {
        // .nonactivatingPanel goes in at creation: added later, the window
        // server may still activate the app on a click.
        let panel = CardPanel(
            contentRect: NSRect(x: 0, y: 0, width: 480, height: 320),
            styleMask: styleMask.union(.nonactivatingPanel),
            backing: .buffered, defer: true
        )
        panel.contentViewController = hosting
        panel.title = title
        panel.level = .floating
        panel.hidesOnDeactivate = false  // the app is usually not active
        panel.isReleasedWhenClosed = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.layoutIfNeeded()  // the card's real size, before centering
        panel.center()
        return panel
    }

    /// Close the current card window without treating it as the user's Deny.
    private func dropWindow() {
        window?.delegate = nil
        window?.close()
        window = nil
        windowDelegate = nil
    }

    private func presentFull(_ payload: ApprovalRequestPayload) {
        dropWindow()

        let content = ApprovalAlert(payload: payload, onDecision: { [weak self] approved, note, editedArgs in
            guard let self, self.presentedId == payload.requestId else { return }
            self.ws?.sendApprovalResponse(
                requestId: payload.requestId,
                approved: approved,
                userNote: note,
                editedArgs: editedArgs
            )
            self.closeWindow()
        }, onAlwaysAllow: { [weak self] note, editedArgs in
            self?.sendAlwaysAllow(payload, note: note, editedArgs: editedArgs)
        }, countdown: countdown)

        let hosting = NSHostingController(rootView: content.appTextSize())
        // Size from preferredContentSize, not Auto Layout constraints: a
        // constraint-sized hosting window can hit AppKit's "needs another
        // Update Constraints pass" abort when its frame changes (crash
        // 2026-11-19, NSWindow _postWindowNeedsUpdateConstraints).
        hosting.sizingOptions = [.preferredContentSize]
        let window = Self.makeCardPanel(hosting, title: "Approval Required", styleMask: [.titled, .closable])
        // #15: the red X (or Cmd-W) is a Deny. AppKit only asks the
        // delegate on a user close, never on our programmatic close() after
        // Approve/Deny, and the presentedId check makes it fire once.
        let delegate = WindowCloseHandler { [weak self] in
            self?.userClosedApproval(requestId: payload.requestId)
        }
        window.delegate = delegate
        self.windowDelegate = delegate
        self.window = window

        // No NSApp.activate (#152): the panel gets the keyboard on its own.
        window.makeKeyAndOrderFront(nil)
        startCountdown(in: window, stopOnKey: false)
    }

    private func presentCode(_ payload: CodeApprovalRequestPayload) {
        codeWindow?.close()

        let content = CodeReviewAlert(payload: payload) { [weak self] approved, editedCode, note, outsideSandbox in
            guard let self, self.presentedCodeId == payload.requestId else { return }
            self.ws?.sendCodeApprovalResponse(
                requestId: payload.requestId,
                approved: approved,
                editedCode: editedCode,
                userNote: note,
                outsideSandbox: outsideSandbox
            )
            self.closeCodeWindow()
        }

        let hosting = NSHostingController(rootView: content.appTextSize())
        hosting.sizingOptions = [.preferredContentSize]  // see presentFull
        let window = Self.makeCardPanel(hosting, title: "Review Generated Tool",
                                        styleMask: [.titled, .closable, .resizable])
        let delegate = WindowCloseHandler { [weak self] in
            self?.userClosedCodeReview(requestId: payload.requestId)
        }
        window.delegate = delegate
        self.codeWindowDelegate = delegate
        self.codeWindow = window

        // No NSApp.activate (#152): the panel gets the keyboard on its own.
        window.makeKeyAndOrderFront(nil)
    }

    /// The user closed the approval window without answering: send one
    /// Deny. State is cleared first, so the WebSocket's `pendingApproval =
    /// nil` re-entering `closeWindow()` finds nothing to close and a second
    /// close (or a late button action) finds no presented request.
    private func userClosedApproval(requestId: String) {
        guard presentedId == requestId else { return }
        // Keep the closing window and its delegate alive until AppKit is
        // done with this close.
        let closing = (window, windowDelegate)
        DispatchQueue.main.async { _ = closing }
        window = nil
        windowDelegate = nil
        presentedId = nil
        countdown?.stop()
        countdown = nil
        ws?.sendApprovalResponse(
            requestId: requestId, approved: false, userNote: nil, editedArgs: nil
        )
    }

    private func userClosedCodeReview(requestId: String) {
        guard presentedCodeId == requestId else { return }
        // Keep the closing window and its delegate alive until AppKit is
        // done with this close.
        let closing = (codeWindow, codeWindowDelegate)
        DispatchQueue.main.async { _ = closing }
        codeWindow = nil
        codeWindowDelegate = nil
        presentedCodeId = nil
        ws?.sendCodeApprovalResponse(
            requestId: requestId, approved: false, editedCode: nil, userNote: nil
        )
    }

    private func closeWindow() {
        countdown?.stop()
        countdown = nil
        window?.delegate = nil
        window?.close()
        window = nil
        windowDelegate = nil
        presentedId = nil
    }

    private func closeCodeWindow() {
        codeWindow?.delegate = nil
        codeWindow?.close()
        codeWindow = nil
        codeWindowDelegate = nil
        presentedCodeId = nil
    }
}

/// Window delegate that reports a user-initiated close (red X / Cmd-W) and
/// lets it proceed.
private final class WindowCloseHandler: NSObject, NSWindowDelegate {
    private let onUserClose: () -> Void

    init(onUserClose: @escaping () -> Void) {
        self.onUserClose = onUserClose
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        onUserClose()
        return true
    }
}

/// The panel behind every card (#83, #152): takes keystrokes without
/// activating the app. Escape is a Deny via the card's cancel button.
private final class CardPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}
