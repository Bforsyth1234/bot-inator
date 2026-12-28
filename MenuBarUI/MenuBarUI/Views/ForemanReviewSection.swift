import AppKit
import SwiftUI

/// #154: the extra part of the approval card for `review_pull_request`: the
/// choice, the comment and a way to read the change on GitHub. It only edits
/// the two bindings; the card's own buttons make the decision. The card asks
/// `canSubmit` whether its Approve button may be pressed.
struct ForemanReviewSection: View {
    let repo: String
    let number: Int
    let autoMerge: Bool
    /// "approve" or "request_changes".
    @Binding var decision: String
    @Binding var comment: String

    static func canSubmit(decision: String, comment: String, autoMerge: Bool) -> Bool {
        switch decision {
        case "approve": return !autoMerge
        case "request_changes":
            return !comment.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        default: return false
        }
    }

    private var needsComment: Bool {
        decision == "request_changes"
            && comment.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForemanDecisionControl(decision: $decision, approveEnabled: !autoMerge)
                .fixedSize()
            if autoMerge {
                Label("Auto-merge is on for this pull request, so approve it on GitHub.",
                      systemImage: "exclamationmark.triangle.fill")
                    .appFont(.secondary)
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }

            VStack(alignment: .leading, spacing: 4) {
                Text("Comment (needed to request changes)")
                    .appFont(.secondary)
                    .foregroundStyle(.secondary)
                TextField("", text: $comment, axis: .vertical)
                    .lineLimit(3...6)
                    .textFieldStyle(.roundedBorder)
                    .accessibilityLabel("Comment")
                if needsComment {
                    Text("Write a comment to request changes.")
                        .appFont(.fine)
                        .foregroundStyle(.orange)
                }
            }

            Button("Open on GitHub") {
                if let url = URL(string: "https://github.com/\(repo)/pull/\(number)") {
                    NSWorkspace.shared.open(url)
                }
            }
            .controlSize(.small)

            Text("Approving here never merges. Merging stays your click on GitHub.")
                .appFont(.secondary)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onAppear { dropBlockedApprove() }
        .onChange(of: autoMerge) { dropBlockedApprove() }
        .onChange(of: decision) { dropBlockedApprove() }
    }

    private func dropBlockedApprove() {
        if autoMerge && decision == "approve" { decision = "request_changes" }
    }
}

/// The two-way segmented choice. AppKit's control, because a segmented
/// `Picker` cannot grey out one of its choices.
private struct ForemanDecisionControl: NSViewRepresentable {
    @Binding var decision: String
    let approveEnabled: Bool

    private static let values = ["approve", "request_changes"]

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeNSView(context: Context) -> NSSegmentedControl {
        let control = NSSegmentedControl(
            labels: ["Approve", "Request changes"], trackingMode: .selectOne,
            target: context.coordinator, action: #selector(Coordinator.changed(_:))
        )
        control.setAccessibilityLabel("Your review")
        return control
    }

    func updateNSView(_ control: NSSegmentedControl, context: Context) {
        context.coordinator.parent = self
        control.setEnabled(approveEnabled, forSegment: 0)
        control.selectedSegment = Self.values.firstIndex(of: decision) ?? -1
    }

    @MainActor
    final class Coordinator: NSObject {
        var parent: ForemanDecisionControl

        init(_ parent: ForemanDecisionControl) { self.parent = parent }

        @objc func changed(_ sender: NSSegmentedControl) {
            let index = sender.selectedSegment
            guard ForemanDecisionControl.values.indices.contains(index) else { return }
            parent.decision = ForemanDecisionControl.values[index]
        }
    }
}
