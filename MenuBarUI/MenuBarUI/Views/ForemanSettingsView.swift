import SwiftUI

/// The `gh` sign-in state inside `GET /api/foreman` (#154).
struct ForemanGh: Decodable, Equatable {
    var available: Bool
    var login: String?
    var error: String?

    enum CodingKeys: String, CodingKey {
        case available, login, error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        available = (try? c.decode(Bool.self, forKey: .available)) ?? false
        login = try? c.decode(String.self, forKey: .login)
        error = try? c.decode(String.self, forKey: .error)
    }
}

/// A pull request waiting for the user's review (#154).
struct ForemanReadyItem: Decodable, Equatable, Identifiable {
    var id: String { "\(repo)#\(number)" }
    var repo: String
    var number: Int
    var title: String
    var url: String
    var status: String?
    var model: String?
    var tier: String?
    var cost: String?
    var autoMerge: Bool

    enum CodingKeys: String, CodingKey {
        case repo, number, title, url, status, model, tier, cost
        case autoMerge = "auto_merge"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        repo = try c.decode(String.self, forKey: .repo)
        number = try c.decode(Int.self, forKey: .number)
        title = (try? c.decode(String.self, forKey: .title)) ?? ""
        url = (try? c.decode(String.self, forKey: .url)) ?? ""
        status = try? c.decode(String.self, forKey: .status)
        model = try? c.decode(String.self, forKey: .model)
        tier = Self.text(c, .tier)
        cost = Self.text(c, .cost)
        autoMerge = (try? c.decode(Bool.self, forKey: .autoMerge)) ?? false
    }

    /// `tier` and `cost` may arrive as a number or a string.
    private static func text(_ c: KeyedDecodingContainer<CodingKeys>, _ key: CodingKeys) -> String? {
        if let value = try? c.decode(String.self, forKey: key) { return value }
        if let value = try? c.decode(Int.self, forKey: key) { return String(value) }
        if let value = try? c.decode(Double.self, forKey: key) { return String(value) }
        return nil
    }
}

/// An issue where the worker asked the user a question (#154).
struct ForemanQuestionItem: Decodable, Equatable, Identifiable {
    var id: String { "\(repo)#\(number)" }
    var repo: String
    var number: Int
    var title: String
    var url: String
    var question: String

    enum CodingKeys: String, CodingKey {
        case repo, number, title, url, question
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        repo = try c.decode(String.self, forKey: .repo)
        number = try c.decode(Int.self, forKey: .number)
        title = (try? c.decode(String.self, forKey: .title)) ?? ""
        url = (try? c.decode(String.self, forKey: .url)) ?? ""
        question = (try? c.decode(String.self, forKey: .question)) ?? ""
    }
}

/// Response of `GET`/`PUT /api/foreman` and `POST /api/foreman/poll` (#154).
private struct ForemanState: Decodable {
    var enabled: Bool
    var locked: Bool
    var repos: [String]
    var botLogin: String
    var gh: ForemanGh?
    var lastPoll: String?
    var lastError: String?
    var ready: [ForemanReadyItem]
    var needsInfo: [ForemanQuestionItem]

    enum CodingKeys: String, CodingKey {
        case enabled, locked, repos, gh, ready
        case botLogin = "bot_login"
        case lastPoll = "last_poll"
        case lastError = "last_error"
        case needsInfo = "needs_info"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        enabled = try c.decode(Bool.self, forKey: .enabled)
        locked = (try? c.decode(Bool.self, forKey: .locked)) ?? false
        repos = (try? c.decode([String].self, forKey: .repos)) ?? []
        botLogin = (try? c.decode(String.self, forKey: .botLogin)) ?? ""
        gh = try? c.decode(ForemanGh.self, forKey: .gh)
        lastPoll = try? c.decode(String.self, forKey: .lastPoll)
        lastError = try? c.decode(String.self, forKey: .lastError)
        ready = (try? c.decode([ForemanReadyItem].self, forKey: .ready)) ?? []
        needsInfo = (try? c.decode([ForemanQuestionItem].self, forKey: .needsInfo)) ?? []
    }
}

private struct ForemanUpdate: Encodable {
    var enabled: Bool?
    var repos: [String]?
    var botLogin: String?

    enum CodingKeys: String, CodingKey {
        case enabled, repos
        case botLogin = "bot_login"
    }
}

@MainActor
final class ForemanSettingsViewModel: ObservableObject {
    @Published private(set) var enabled = false
    @Published private(set) var locked = false
    @Published private(set) var repos: [String] = []
    @Published var repoDraft = ""
    @Published private(set) var botLogin = ""
    @Published var botLoginDraft = ""
    @Published private(set) var gh: ForemanGh?
    @Published private(set) var lastPoll: String?
    @Published private(set) var lastError: String?
    @Published private(set) var ready: [ForemanReadyItem] = []
    @Published private(set) var needsInfo: [ForemanQuestionItem] = []
    @Published private(set) var loaded = false
    @Published private(set) var isBusy = false
    @Published var errorMessage: String?
    @Published var statusMessage: String?

    private let baseURL: URL
    private let session: URLSession

    init(baseURL: URL = URL(string: "http://127.0.0.1:8000")!,
         session: URLSession = .shared) {
        self.baseURL = baseURL
        self.session = session
    }

    var botLoginChanged: Bool {
        botLoginDraft.trimmingCharacters(in: .whitespaces) != botLogin
    }

    func refresh() async {
        await send(method: "GET", path: "api/foreman", body: nil, status: nil)
    }

    func setEnabled(_ value: Bool) async {
        enabled = value
        await send(method: "PUT", path: "api/foreman", body: ForemanUpdate(enabled: value),
                   status: value ? "foreman-inator is connected." : "foreman-inator is off.")
    }

    func addRepo() async {
        let value = repoDraft.trimmingCharacters(in: .whitespaces)
        guard !value.isEmpty, !isBusy else { return }
        guard !repos.contains(value) else {
            errorMessage = "\(value) is already in the list."
            return
        }
        if await send(method: "PUT", path: "api/foreman",
                      body: ForemanUpdate(repos: repos + [value]), status: "Repository added.") {
            repoDraft = ""
        }
    }

    func removeRepo(_ repo: String) async {
        await send(method: "PUT", path: "api/foreman",
                   body: ForemanUpdate(repos: repos.filter { $0 != repo }),
                   status: "Repository removed.")
    }

    func saveBotLogin() async {
        guard botLoginChanged, !isBusy else { return }
        let value = botLoginDraft.trimmingCharacters(in: .whitespaces)
        if await send(method: "PUT", path: "api/foreman",
                      body: ForemanUpdate(botLogin: value), status: "Bot account saved.") {
            botLoginDraft = botLogin
        }
    }

    func checkNow() async {
        await send(method: "POST", path: "api/foreman/poll", body: nil, status: nil)
    }

    @discardableResult
    private func send(method: String, path: String, body: ForemanUpdate?, status: String?) async -> Bool {
        isBusy = true
        defer { isBusy = false }
        do {
            var request = try DaemonAuth.request(
                baseURL.appendingPathComponent(path), method: method
            )
            if let body {
                request.setValue("application/json", forHTTPHeaderField: "Content-Type")
                request.httpBody = try JSONEncoder().encode(body)
            }
            let (data, response) = try await session.data(for: request)
            try DaemonAuth.checkAuth(response)
            try Self.checkStatus(response, data)
            apply(try JSONDecoder().decode(ForemanState.self, from: data))
            errorMessage = nil
            statusMessage = status
            return true
        } catch {
            let prefix = body != nil ? "Save failed: " : (method == "POST" ? "Check failed: " : "")
            errorMessage = prefix + error.localizedDescription
            statusMessage = nil
            if body != nil { await reload() }
            return false
        }
    }

    /// After a failed save, show what the daemon actually has.
    private func reload() async {
        guard let request = try? DaemonAuth.request(
            baseURL.appendingPathComponent("api/foreman")
        ), let (data, _) = try? await session.data(for: request),
        let state = try? JSONDecoder().decode(ForemanState.self, from: data)
        else { return }
        apply(state)
    }

    private func apply(_ state: ForemanState) {
        // Keep what the user is still typing in the bot account field.
        if !botLoginChanged { botLoginDraft = state.botLogin }
        enabled = state.enabled
        locked = state.locked
        repos = state.repos
        botLogin = state.botLogin
        gh = state.gh
        lastPoll = state.lastPoll
        lastError = state.lastError
        ready = state.ready
        needsInfo = state.needsInfo
        loaded = true
    }

    /// FastAPI's `detail` is a string, or a list of `{"msg": …}` for a 422.
    private static func checkStatus(_ response: URLResponse, _ data: Data) throws {
        guard let http = response as? HTTPURLResponse,
              !(200..<300).contains(http.statusCode) else { return }
        let raw = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"]
        var detail = raw as? String
        if detail == nil, let items = raw as? [[String: Any]] {
            let messages = items.compactMap { $0["msg"] as? String }
            if !messages.isEmpty { detail = messages.joined(separator: " ") }
        }
        throw NSError(
            domain: "Foreman", code: http.statusCode,
            userInfo: [NSLocalizedDescriptionKey: detail ?? "HTTP \(http.statusCode)"]
        )
    }
}

/// "foreman-inator" section for Settings (#154): the switch, the `gh` sign-in,
/// the repositories, "Check now" and what is waiting on the user. Embed inside
/// a `Form` with one line: `ForemanSettingsView()`.
struct ForemanSettingsView: View {
    @StateObject private var viewModel = ForemanSettingsViewModel()

    var body: some View {
        Section {
            Toggle("Connect to foreman-inator (GitHub)", isOn: Binding(
                get: { viewModel.enabled },
                set: { value in Task { await viewModel.setEnabled(value) } }
            ))
            .disabled(!viewModel.loaded || viewModel.isBusy || viewModel.locked)
            if viewModel.locked {
                quiet("Set by AGENT_FOREMAN in the daemon's shell; unset it there to change it here.")
            }
            quiet("When this is on, bot-inator reads the repositories below on GitHub every couple "
                  + "of minutes, using your gh login. Every call is listed in the Privacy ledger. "
                  + "Nothing is opened, labeled or reviewed without a card.")

            if let gh = viewModel.gh {
                ghRow(gh)
            }

            repoRows

            HStack {
                TextField("Bot account", text: $viewModel.botLoginDraft)
                    .appFont(.body)
                    .textFieldStyle(.roundedBorder)
                    .disabled(!viewModel.loaded)
                    .onSubmit { Task { await viewModel.saveBotLogin() } }
                Button("Save") { Task { await viewModel.saveBotLogin() } }
                    .appFont(.label)
                    .disabled(!viewModel.loaded || viewModel.isBusy || !viewModel.botLoginChanged)
            }
            quiet("The GitHub account that foreman-inator opens pull requests with.")

            HStack {
                Button("Check now") { Task { await viewModel.checkNow() } }
                    .disabled(!viewModel.loaded || !viewModel.enabled || viewModel.isBusy)
                if viewModel.isBusy { ProgressView().controlSize(.small) }
                Spacer()
                quiet(lastCheckText)
            }
            if let lastError = viewModel.lastError, !lastError.isEmpty {
                warning("Last check: \(lastError)")
            }
            if let status = viewModel.statusMessage {
                quiet(status)
            }
            if let error = viewModel.errorMessage {
                warning(error)
            }

            Text("Ready for your review")
                .appFont(.secondary, weight: .semibold)
            if viewModel.ready.isEmpty {
                quiet("Nothing is ready for review.")
            }
            ForEach(viewModel.ready) { item in
                readyRow(item)
            }

            Text("Waiting on your answer")
                .appFont(.secondary, weight: .semibold)
            if viewModel.needsInfo.isEmpty {
                quiet("No questions for you.")
            }
            ForEach(viewModel.needsInfo) { item in
                questionRow(item)
            }
        } header: {
            Text("foreman-inator")
        }
        .task { await viewModel.refresh() }
    }

    @ViewBuilder
    private var repoRows: some View {
        Text("Repositories")
            .appFont(.secondary, weight: .semibold)
        if viewModel.repos.isEmpty {
            quiet("No repositories yet.")
        }
        ForEach(viewModel.repos, id: \.self) { repo in
            HStack {
                Text(repo).appFont(.body).textSelection(.enabled)
                Spacer()
                Button("Remove") { Task { await viewModel.removeRepo(repo) } }
                    .buttonStyle(.borderless)
                    .appFont(.secondary)
                    .disabled(viewModel.isBusy)
            }
        }
        HStack {
            TextField("owner/name", text: $viewModel.repoDraft)
                .appFont(.body)
                .textFieldStyle(.roundedBorder)
                .disabled(!viewModel.loaded)
                .onSubmit { Task { await viewModel.addRepo() } }
            Button("Add") { Task { await viewModel.addRepo() } }
                .appFont(.label)
                .disabled(!viewModel.loaded || viewModel.isBusy
                          || viewModel.repoDraft.trimmingCharacters(in: .whitespaces).isEmpty)
        }
    }

    @ViewBuilder
    private func ghRow(_ gh: ForemanGh) -> some View {
        if gh.available, let login = gh.login, !login.isEmpty, (gh.error ?? "").isEmpty {
            quiet("Signed in to GitHub as \(login)")
        } else if let error = gh.error, !error.isEmpty {
            warning(error)
        } else if !gh.available {
            warning("The gh command was not found. Install GitHub CLI and run gh auth login.")
        } else {
            warning("Not signed in to GitHub. Run gh auth login.")
        }
    }

    private func readyRow(_ item: ForemanReadyItem) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(item.title)
                .appFont(.body)
                .fixedSize(horizontal: false, vertical: true)
            quiet("\(item.repo) #\(item.number)")
            let details = Self.details(item)
            if !details.isEmpty {
                quiet(details)
            }
            if item.autoMerge {
                Text("auto-merge is on")
                    .appFont(.fine)
                    .foregroundStyle(.orange)
            }
            link(item.url)
        }
        .padding(.vertical, 2)
    }

    private func questionRow(_ item: ForemanQuestionItem) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(item.title)
                .appFont(.body)
                .fixedSize(horizontal: false, vertical: true)
            quiet("\(item.repo) #\(item.number)")
            Text(item.question)
                .appFont(.secondary)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            link(item.url)
        }
        .padding(.vertical, 2)
    }

    @ViewBuilder
    private func link(_ text: String) -> some View {
        // Only web links: the address comes from outside the app.
        if let url = URL(string: text), url.scheme?.lowercased() == "https" {
            Link("Open on GitHub", destination: url)
                .appFont(.secondary)
        }
    }

    private func quiet(_ text: String) -> some View {
        Text(text)
            .appFont(.secondary)
            .foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func warning(_ text: String) -> some View {
        Label(text, systemImage: "exclamationmark.triangle.fill")
            .appFont(.secondary)
            .foregroundStyle(.orange)
    }

    private var lastCheckText: String {
        guard let raw = viewModel.lastPoll, !raw.isEmpty else { return "Not checked yet." }
        guard let date = Self.date(from: raw) else { return "Last checked: \(raw)" }
        return "Last checked: " + date.formatted(date: .abbreviated, time: .shortened)
    }

    /// ISO 8601, with or without fractions of a second and a time zone.
    private static func date(from text: String) -> Date? {
        let iso = ISO8601DateFormatter()
        if let date = iso.date(from: text) { return date }
        iso.formatOptions.insert(.withFractionalSeconds)
        if let date = iso.date(from: text) { return date }
        let local = DateFormatter()
        local.locale = Locale(identifier: "en_US_POSIX")
        for format in ["yyyy-MM-dd'T'HH:mm:ss.SSSSSS", "yyyy-MM-dd'T'HH:mm:ss"] {
            local.dateFormat = format
            if let date = local.date(from: text) { return date }
        }
        return nil
    }

    private static func details(_ item: ForemanReadyItem) -> String {
        var parts: [String] = []
        if let status = item.status, !status.isEmpty { parts.append(status) }
        if let model = item.model, !model.isEmpty { parts.append("model \(model)") }
        if let tier = item.tier, !tier.isEmpty { parts.append("tier \(tier)") }
        if let cost = item.cost, !cost.isEmpty { parts.append("cost \(cost)") }
        return parts.joined(separator: " · ")
    }
}
