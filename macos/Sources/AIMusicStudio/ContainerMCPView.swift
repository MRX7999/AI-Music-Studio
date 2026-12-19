import SwiftUI
import AppKit

// MARK: - First-launch & Toolbar Setup Sheet (Container + MCP)

/// Unified onboarding and management sheet for the isolated App Container and MCP Server.
/// Shown automatically on first launch until dismissed, and always accessible from the TopBar MCP button.
struct ContainerMCPSheet: View {
    @EnvironmentObject var store: StudioStore
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(spacing: 0) {
            // Header
            HStack(spacing: 12) {
                Image(systemName: "shippingbox.and.arrow.backward.fill")
                    .font(.system(size: 26))
                    .foregroundStyle(LinearGradient(colors: [Theme.accent, Theme.purple],
                                                    startPoint: .topLeading, endPoint: .bottomTrailing))
                VStack(alignment: .leading, spacing: 2) {
                    Text(T("App Container & MCP Setup", "Контейнер компонентов и MCP"))
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundColor(Theme.text)
                    Text(T("Install local AI components (ACE-Step 1.5, ffmpeg, Demucs, Whisper) into an isolated app container and connect MCP to your AI assistants.",
                           "Установите локальные AI-компоненты (ACE-Step 1.5, ffmpeg, Demucs, Whisper) в изолированный контейнер приложения и подключите MCP к нейросетям."))
                        .font(.system(size: 11))
                        .foregroundColor(Theme.text2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer()
            }
            .padding(16)
            .background(Theme.bg1)

            Rectangle().fill(Theme.stroke).frame(height: 1)

            // Tab switcher
            HStack {
                Segmented(selection: $store.setupTab, options: [
                    (0, T("App Container", "Контейнер приложения")),
                    (1, T("MCP Server (AI Control)", "MCP-сервер (управление ИИ)")),
                ], height: 28)
                .frame(width: 440)
                Spacer()
                statusPills
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 10)
            .background(Theme.bg0)

            Rectangle().fill(Theme.stroke).frame(height: 1)

            // Body
            if store.setupTab == 0 {
                ContainerPanelView()
            } else {
                MCPPanelView()
            }

            Rectangle().fill(Theme.stroke).frame(height: 1)

            // Footer
            HStack(spacing: 12) {
                Toggle(T("Don't show automatically on launch", "Не показывать автоматически при запуске"),
                       isOn: $store.dontShowSetupOnLaunch)
                    .toggleStyle(.checkbox)
                    .font(.system(size: 11))
                    .foregroundColor(Theme.text2)
                Spacer()
                Button(T("Done", "Готово")) {
                    store.showSetupSheet = false
                    dismiss()
                }
                .buttonStyle(StudioButtonStyle(prominent: true))
                .keyboardShortcut(.defaultAction)
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            .background(Theme.bg1)
        }
        .frame(width: 820, height: 660)
        .background(Theme.bg0)
        .preferredColorScheme(.dark)
        .task {
            await store.refreshContainer()
            await store.refreshMCP()
        }
    }

    private var statusPills: some View {
        HStack(spacing: 8) {
            Badge(text: store.aceStepRunning ? "ACE-Step ON" : (store.aceStepInstalled ? "ACE-Step OFF" : "ACE-Step —"),
                  color: store.aceStepRunning ? Theme.green : (store.aceStepInstalled ? Theme.yellow : Theme.text3))
            Badge(text: store.mcpConfiguredCount > 0
                  ? T("MCP: \(store.mcpConfiguredCount) client(s)", "MCP: \(store.mcpConfiguredCount) кл.")
                  : T("MCP: not connected", "MCP: не подключён"),
                  color: store.mcpConfiguredCount > 0 ? Theme.green : Theme.accent)
        }
    }
}

// MARK: - Settings Tab (Container & MCP)

struct ContainerMCPSettings: View {
    @EnvironmentObject var store: StudioStore
    @State private var tab = 0

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Segmented(selection: $tab, options: [
                    (0, T("App Container", "Контейнер приложения")),
                    (1, T("MCP Server", "MCP-сервер")),
                ], height: 26)
                .frame(width: 340)
                Spacer()
                Button(T("Refresh", "Обновить")) {
                    Task {
                        await store.refreshContainer(probe: true)
                        await store.refreshMCP()
                    }
                }
                .buttonStyle(StudioButtonStyle(compact: true))
                .disabled(store.containerBusy || store.mcpBusy)
            }
            .padding(.horizontal, 16)
            .padding(.top, 12)
            .padding(.bottom, 8)
            .background(Theme.bg0)

            Rectangle().fill(Theme.stroke).frame(height: 1)

            if tab == 0 {
                ContainerPanelView()
            } else {
                MCPPanelView()
            }
        }
        .background(Theme.bg0)
        .task {
            await store.refreshContainer()
            await store.refreshMCP()
        }
    }
}

// MARK: - App Container Panel

struct ContainerPanelView: View {
    @EnvironmentObject var store: StudioStore
    @State private var confirmWipe = false
    @State private var aceLogText = ""
    @State private var showAceLogs = false

    private static let componentOrder = [
        "ffmpeg", "acestep", "demucs_mlx", "demucs", "mlx_whisper", "whisper",
        "mflux", "matchering", "aigm", "mlx_rvc", "audiosr",
    ]

    private var st: JSONValue { store.containerStatus }
    private var rootPath: String { st.str("root", "~/Library/Application Support/AI Music Studio/container") }
    private var uvInstalled: Bool { st["uv"]?["installed"]?.bool == true }
    private var sizeHuman: String { st.str("size_human", "0 B") }

    var body: some View {
        SettingsScroll {
            // Overview & quick presets
            SectionCard(title: T("Isolated App Container", "Изолированный контейнер приложения"),
                        icon: "shippingbox", collapsible: false) {
                Text(T("All local runtimes (uv, Python 3.11, ffmpeg, ACE-Step 1.5, Demucs, Whisper, Z-Image, Matchering) install inside a single self-contained folder on Apple Silicon with native Metal/MLX acceleration — zero system pollution and one-click removal.",
                       "Все локальные компоненты (uv, Python 3.11, ffmpeg, ACE-Step 1.5, Demucs, Whisper, Z-Image, Matchering) ставятся в одну изолированную папку с нативным ускорением Metal/MLX на Apple Silicon — без мусора в системе и с удалением в 1 клик."))
                    .font(.system(size: 10))
                    .foregroundColor(Theme.text3)
                    .fixedSize(horizontal: false, vertical: true)

                InfoLine(label: T("Folder", "Папка"), value: rootPath)
                HStack(spacing: 16) {
                    InfoLine(label: T("Disk usage", "Размер на диске"), value: sizeHuman)
                    InfoLine(label: "uv runtime",
                             value: uvInstalled ? T("installed", "установлен") : T("will download on install", "скачается при установке"),
                             color: uvInstalled ? Theme.green : Theme.text2)
                }

                // Preset buttons
                HStack(spacing: 8) {
                    Button {
                        Task { await store.installAndStartAceStep() }
                    } label: {
                        Label(store.aceStepInstalled
                              ? (store.aceStepRunning ? T("ACE-Step Running", "ACE-Step запущен")
                                                      : T("Start ACE-Step 1.5", "Запустить ACE-Step 1.5"))
                              : T("Install & Start ACE-Step 1.5", "Установить и запустить ACE-Step 1.5"),
                              systemImage: store.aceStepRunning ? "checkmark.circle.fill" : "play.circle.fill")
                    }
                    .buttonStyle(StudioButtonStyle(prominent: !store.aceStepRunning, compact: true))
                    .disabled(store.containerBusy)

                    Button(T("Install Essential", "Установить базовый набор")) {
                        Task { await store.installContainer(preset: "essential") }
                    }
                    .buttonStyle(StudioButtonStyle(compact: true))
                    .disabled(store.containerBusy)
                    .help(T("ffmpeg + Demucs + Whisper + Matchering", "ffmpeg + Demucs + Whisper + Matchering"))

                    Button(T("Install All", "Установить всё")) {
                        Task { await store.installContainer(preset: "full") }
                    }
                    .buttonStyle(StudioButtonStyle(compact: true))
                    .disabled(store.containerBusy)

                    Spacer()

                    Button(T("Reveal", "В Finder")) {
                        try? FileManager.default.createDirectory(atPath: rootPath, withIntermediateDirectories: true)
                        store.reveal(rootPath)
                    }
                    .buttonStyle(StudioButtonStyle(compact: true))

                    Button(T("Remove Container…", "Удалить…")) { confirmWipe = true }
                        .buttonStyle(StudioButtonStyle(destructive: true, compact: true))
                        .disabled(store.containerBusy || !st.flag("exists"))
                }
            }

            // Live install progress & log
            if store.containerBusy || !store.containerLog.isEmpty {
                SectionCard(title: T("Container Activity", "Ход установки"), icon: "terminal", collapsible: false) {
                    HStack(spacing: 10) {
                        if store.containerBusy {
                            ProgressView(value: min(max(store.containerProgress, 0), 1))
                                .tint(Theme.accent)
                            Button(T("Cancel", "Отмена")) { store.cancelContainerInstall() }
                                .buttonStyle(StudioButtonStyle(destructive: true, compact: true))
                        }
                    }
                    if !store.containerMessage.isEmpty {
                        Text(store.containerMessage)
                            .font(.system(size: 11, weight: .medium))
                            .foregroundColor(Theme.text)
                            .textSelection(.enabled)
                    }
                    if !store.containerLog.isEmpty {
                        ScrollView {
                            Text(store.containerLog.suffix(120).joined(separator: "\n"))
                                .font(Theme.monoSmall)
                                .foregroundColor(Theme.text2)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(6)
                        }
                        .frame(height: 110)
                        .background(RoundedRectangle(cornerRadius: 6).fill(Theme.bg0))
                    }
                }
            }

            // Managed ACE-Step 1.5 server card
            SectionCard(title: T("ACE-Step 1.5 Local Server", "Локальный сервер ACE-Step 1.5"),
                        icon: "music.note.house", collapsible: false) {
                let svc = st["acestep_service"] ?? .null
                let url = svc.str("url", "http://127.0.0.1:8001")
                HStack(spacing: 8) {
                    Circle()
                        .fill(store.aceStepRunning ? Theme.green : (store.aceStepInstalled ? Theme.yellow : Theme.text3))
                        .frame(width: 8, height: 8)
                    Text(store.aceStepRunning
                         ? T("Running at \(url)", "Работает на \(url)")
                         : (store.aceStepInstalled
                            ? T("Installed in container (stopped)", "Установлен в контейнере (остановлен)")
                            : T("Not installed yet (~3–8 GB with model weights on first run)",
                                "Ещё не установлен (~3–8 ГБ с весами модели при первом запуске)")))
                        .font(.system(size: 11, weight: .medium))
                        .foregroundColor(Theme.text)
                    Spacer()
                    if !store.aceStepInstalled {
                        Button(T("Install ACE-Step 1.5", "Установить ACE-Step 1.5")) {
                            Task { await store.installContainer(preset: "acestep") }
                        }
                        .buttonStyle(StudioButtonStyle(prominent: true, compact: true))
                        .disabled(store.containerBusy)
                    } else if store.aceStepRunning {
                        if store.aceStepManaged {
                            Button(T("Stop Server", "Остановить сервер")) {
                                Task { await store.acestepControl("stop") }
                            }
                            .buttonStyle(StudioButtonStyle(destructive: true, compact: true))
                            .disabled(store.containerBusy)
                        } else {
                            Badge(text: T("EXTERNAL", "ВНЕШНИЙ"), color: Theme.blue)
                        }
                    } else {
                        Button(T("Start Server", "Запустить сервер")) {
                            Task { await store.acestepControl("start") }
                        }
                        .buttonStyle(StudioButtonStyle(prominent: true, compact: true))
                        .disabled(store.containerBusy)
                    }
                    if store.aceStepInstalled {
                        Button(T("Logs", "Логи")) { Task { await loadAceLogs() } }
                            .buttonStyle(StudioButtonStyle(compact: true))
                    }
                }
                if showAceLogs && !aceLogText.isEmpty {
                    ScrollView {
                        Text(aceLogText)
                            .font(Theme.monoSmall)
                            .foregroundColor(Theme.text2)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(6)
                    }
                    .frame(height: 100)
                    .background(RoundedRectangle(cornerRadius: 6).fill(Theme.bg0))
                }
            }

            // Individual components list
            SectionCard(title: T("Components", "Компоненты"), icon: "square.stack.3d.up", collapsible: false) {
                let comps = st["components"] ?? .null
                ForEach(Self.componentOrder, id: \.self) { id in
                    if let c = comps[id], !c.isNull {
                        componentRow(id: id, info: c)
                    }
                }
            }
        }
        .alert(T("Remove App Container?", "Удалить контейнер приложения?"), isPresented: $confirmWipe) {
            Button(T("Cancel", "Отмена"), role: .cancel) {}
            Button(T("Remove Everything", "Удалить всё"), role: .destructive) {
                Task { await store.uninstallContainer(wipeAll: true) }
            }
        } message: {
            Text(T("This stops ACE-Step and deletes \(rootPath) (all container runtimes and caches). Your music projects and sessions are never touched.",
                   "Остановит ACE-Step и удалит папку \(rootPath) со всеми компонентами и кэшем. Ваши музыкальные проекты и сессии останутся нетронутыми."))
        }
    }

    @ViewBuilder
    private func componentRow(id: String, info: JSONValue) -> some View {
        let installed = info.flag("installed")
        let inContainer = info.flag("in_container")
        let supported = info.flag("supported", true)
        HStack(spacing: 8) {
            Circle()
                .fill(installed ? Theme.green : (supported ? Theme.text3 : Theme.red))
                .frame(width: 7, height: 7)
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 6) {
                    Text(L10n.isRussian ? info.str("label_ru", info.str("label", id)) : info.str("label", id))
                        .font(.system(size: 11, weight: .medium))
                        .foregroundColor(Theme.text)
                    if inContainer {
                        Badge(text: T("CONTAINER", "КОНТЕЙНЕР"), color: Theme.green)
                    } else if installed {
                        Badge(text: T("SYSTEM", "СИСТЕМА"), color: Theme.blue)
                    }
                    if !supported {
                        Badge(text: "Apple Silicon", color: Theme.red)
                    }
                }
                Text(L10n.isRussian ? info.str("description_ru", info.str("description")) : info.str("description"))
                    .font(.system(size: 9))
                    .foregroundColor(Theme.text3)
                    .lineLimit(2)
            }
            Spacer()
            if inContainer {
                Button(T("Remove", "Удалить")) {
                    Task { await store.uninstallContainer(components: [id]) }
                }
                .buttonStyle(StudioButtonStyle(destructive: true, compact: true))
                .disabled(store.containerBusy)
            } else if supported {
                Button(installed ? T("Install in Container", "В контейнер") : T("Install", "Установить")) {
                    Task { await store.installContainer(components: [id]) }
                }
                .buttonStyle(StudioButtonStyle(prominent: !installed && (id == "ffmpeg" || id == "acestep"), compact: true))
                .disabled(store.containerBusy)
            }
        }
        .padding(8)
        .background(RoundedRectangle(cornerRadius: 6).fill(Theme.bg1))
    }

    private func loadAceLogs() async {
        if let res = try? await store.engine.call("container.acestep", ["action": "logs", "lines": 80]) {
            let lines = res.list("lines").compactMap { $0.string }
            aceLogText = lines.isEmpty ? T("(log is empty)", "(лог пуст)") : lines.joined(separator: "\n")
            showAceLogs = true
        }
    }
}

// MARK: - MCP Server Panel

struct MCPPanelView: View {
    @EnvironmentObject var store: StudioStore

    private var st: JSONValue { store.mcpStatus }
    private var clients: [JSONValue] { st.list("clients") }
    private var toolCount: Int { st["tool_count"]?.int ?? 37 }
    private var resourceCount: Int { st["resource_count"]?.int ?? 8 }
    private var promptCount: Int { st["prompt_count"]?.int ?? 4 }
    private var detectedCount: Int { st["detected_count"]?.int ?? 0 }

    var body: some View {
        SettingsScroll {
            // MCP overview & 1-click install all + self-test
            SectionCard(title: T("Model Context Protocol (MCP) Server", "MCP-сервер для управления нейросетями"),
                        icon: "sparkles", collapsible: false) {
                Text(T("Gives Claude Desktop, Claude Code, Cursor, Windsurf, VS Code or any MCP-compatible AI full control over generation, 3D stage mixing, mastering, release packaging, publishing and container management.",
                       "Даёт Claude Desktop, Claude Code, Cursor, Windsurf, VS Code или любой MCP-нейросети полное управление генерацией, 3D-сведением, мастерингом, сборкой релизов, публикацией и контейнером."))
                    .font(.system(size: 10))
                    .foregroundColor(Theme.text3)
                    .fixedSize(horizontal: false, vertical: true)

                HStack(spacing: 14) {
                    InfoLine(label: T("Capabilities", "Возможности"),
                             value: T("\(toolCount) tools · \(resourceCount) resources · \(promptCount) prompts",
                                      "\(toolCount) инстр. · \(resourceCount) рес. · \(promptCount) промптов"))
                    InfoLine(label: T("Connected clients", "Подключено клиентов"),
                             value: "\(store.mcpConfiguredCount)",
                             color: store.mcpConfiguredCount > 0 ? Theme.green : Theme.yellow)
                }

                ToggleRow(label: T("Allow MCP to read saved API keys from macOS Keychain (AMS_LOAD_KEYCHAIN=1)",
                                   "Разрешить MCP читать сохранённые API-ключи из Keychain macOS (AMS_LOAD_KEYCHAIN=1)"),
                          isOn: $store.mcpLoadKeychain)

                HStack(spacing: 8) {
                    Button {
                        Task { await store.installMCP(clients: nil) }
                    } label: {
                        Label(detectedCount > 0
                              ? T("Install into All Detected Clients (\(detectedCount))",
                                  "Установить во все найденные клиенты (\(detectedCount))")
                              : T("Create CLI MCP Launcher", "Создать CLI-запускатель MCP"),
                              systemImage: "bolt.fill")
                    }
                    .buttonStyle(StudioButtonStyle(prominent: true, compact: true))
                    .disabled(store.mcpBusy)

                    Button {
                        Task { await store.testMCP() }
                    } label: {
                        Label(T("Test MCP Server", "Проверить MCP-сервер"), systemImage: "checkmark.shield")
                    }
                    .buttonStyle(StudioButtonStyle(compact: true))
                    .disabled(store.mcpBusy)

                    if store.mcpBusy { ProgressView().controlSize(.small) }
                    Spacer()
                }

                // Live self-test result pill
                if !store.mcpTestResult.isNull {
                    let ok = store.mcpTestResult.flag("ok")
                    HStack(spacing: 8) {
                        Image(systemName: ok ? "checkmark.circle.fill" : "xmark.octagon.fill")
                            .foregroundColor(ok ? Theme.green : Theme.red)
                        Text(ok
                             ? T("Self-test passed: v\(store.mcpTestResult.str("version")) · \(store.mcpTestResult["tools"]?.int ?? 0) tools · protocol \(store.mcpTestResult.str("protocol_version")) · \(store.mcpTestResult["latency_ms"]?.int ?? 0) ms",
                                 "Самотест пройден: v\(store.mcpTestResult.str("version")) · \(store.mcpTestResult["tools"]?.int ?? 0) инстр. · протокол \(store.mcpTestResult.str("protocol_version")) · \(store.mcpTestResult["latency_ms"]?.int ?? 0) мс")
                             : T("Self-test failed: ", "Ошибка самотеста: ") + store.mcpTestResult.str("stderr"))
                            .font(.system(size: 10))
                            .foregroundColor(ok ? Theme.green : Theme.red)
                            .textSelection(.enabled)
                    }
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: 6).fill((ok ? Theme.green : Theme.red).opacity(0.08)))
                }
            }

            // Detected AI clients list with 1-click Install / Update / Remove
            SectionCard(title: T("AI Clients on this Mac", "AI-клиенты на этом Mac"),
                        icon: "desktopcomputer", collapsible: false) {
                Text(T("Installing safely updates only the `ai-music-studio` entry (with an automatic `.ams-bak` backup of your existing config). Restart the AI client after installing.",
                       "Установка безопасно обновляет только запись `ai-music-studio` (с автоматическим бэкапом `.ams-bak` текущего конфига). После установки перезапустите AI-клиент."))
                    .font(.system(size: 10))
                    .foregroundColor(Theme.text3)
                    .fixedSize(horizontal: false, vertical: true)

                ForEach(clients, id: \.self) { c in
                    clientRow(c)
                }
            }

            // Manual JSON + Claude CLI + Shim
            SectionCard(title: T("Manual / Custom AI Client Config", "Ручная настройка для любых клиентов"),
                        icon: "curlybraces", collapsible: false) {
                let snippet = st.str("snippet_json")
                let claudeCmd = st.str("claude_cli_cmd")
                let shimPath = st.str("shim_path")

                if !snippet.isEmpty {
                    HStack {
                        Caption(text: "mcpServers JSON")
                        Spacer()
                        Button(T("Copy JSON", "Копировать JSON")) {
                            copyText(snippet, toast: T("MCP JSON copied", "MCP JSON скопирован"))
                        }
                        .buttonStyle(StudioButtonStyle(compact: true))
                    }
                    ScrollView {
                        Text(snippet)
                            .font(Theme.monoSmall)
                            .foregroundColor(Theme.accent2)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(8)
                    }
                    .frame(height: 120)
                    .background(RoundedRectangle(cornerRadius: 6).fill(Theme.bg0))
                }

                if !claudeCmd.isEmpty {
                    HStack(spacing: 8) {
                        Text(claudeCmd)
                            .font(Theme.monoSmall)
                            .foregroundColor(Theme.text2)
                            .lineLimit(1)
                            .truncationMode(.middle)
                            .textSelection(.enabled)
                        Spacer()
                        Button(T("Copy Claude CLI", "Копировать команду Claude")) {
                            copyText(claudeCmd, toast: T("Command copied", "Команда скопирована"))
                        }
                        .buttonStyle(StudioButtonStyle(compact: true))
                    }
                }

                if !shimPath.isEmpty {
                    HStack(spacing: 8) {
                        InfoLine(label: T("CLI launcher", "CLI-запускатель"), value: shimPath)
                        Button(T("Copy Path", "Копировать путь")) {
                            copyText(shimPath, toast: T("Launcher path copied", "Путь скопирован"))
                        }
                        .buttonStyle(StudioButtonStyle(compact: true))
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func clientRow(_ c: JSONValue) -> some View {
        let id = c.str("id")
        let name = c.str("name", id)
        let detected = c.flag("detected")
        let configured = c.flag("configured")
        let upToDate = c.flag("up_to_date")
        let cfgPath = c.str("config_path")
        let parseErr = c.str("parse_error")

        HStack(spacing: 8) {
            Circle()
                .fill(configured ? (upToDate ? Theme.green : Theme.yellow) : (detected ? Theme.accent : Theme.text3))
                .frame(width: 7, height: 7)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(name).font(.system(size: 11, weight: .semibold)).foregroundColor(Theme.text)
                    if detected {
                        Badge(text: T("DETECTED", "НАЙДЕН"), color: Theme.blue)
                    }
                    if configured {
                        Badge(text: upToDate ? T("CONNECTED", "ПОДКЛЮЧЁН") : T("UPDATE", "ОБНОВИТЬ"),
                              color: upToDate ? Theme.green : Theme.yellow)
                    }
                }
                Text(cfgPath)
                    .font(Theme.monoSmall)
                    .foregroundColor(Theme.text3)
                    .lineLimit(1)
                    .truncationMode(.middle)
                if !parseErr.isEmpty {
                    Text(T("JSON error: ", "Ошибка JSON: ") + parseErr)
                        .font(.system(size: 9))
                        .foregroundColor(Theme.red)
                }
            }
            Spacer()
            if configured {
                if !upToDate {
                    Button(T("Update", "Обновить")) {
                        Task { await store.installMCP(clients: [id]) }
                    }
                    .buttonStyle(StudioButtonStyle(prominent: true, compact: true))
                    .disabled(store.mcpBusy)
                }
                Button(T("Remove", "Удалить")) {
                    Task { await store.uninstallMCP(client: id) }
                }
                .buttonStyle(StudioButtonStyle(destructive: true, compact: true))
                .disabled(store.mcpBusy)
            } else {
                Button(T("Install", "Установить")) {
                    Task { await store.installMCP(clients: [id]) }
                }
                .buttonStyle(StudioButtonStyle(prominent: detected, compact: true))
                .disabled(store.mcpBusy)
            }
        }
        .padding(8)
        .background(RoundedRectangle(cornerRadius: 6).fill(Theme.bg1))
    }

    private func copyText(_ s: String, toast: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(s, forType: .string)
        store.show(toast)
    }
}
