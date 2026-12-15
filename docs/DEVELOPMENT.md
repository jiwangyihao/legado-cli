# 开发指南 / Development guide

[中文快速安装](../README.md) · [English quick start](../README.en.md) · [书源实战 Skill](../skills/legado-cli/SKILL.md)

## 构建与更新 / Build and update

普通用户请直接按 [README](../README.md) 使用预构建发行包与一行 `install.sh`（仅需 Java 21 运行时，无需 `git clone`、子模块或 Gradle）。以下命令仅用于**从源码构建、开发与发版**，在 `legado-cli` 仓库根目录执行，不是在安装后的 Skill 目录。

End users should install the prebuilt release via `install.sh` in the [README](../README.en.md) (Java 21 runtime only — no `git clone`, submodules, or Gradle). Run the commands below only when building from source or developing in the repository root:

- **运行期（预构建包）**：仅需 **Java 21 JRE**（不查 `javac`、不依赖 `gradle/jdk.sh` / `gradlew` / `.git` / `upstream/legado`）。`bin/legado-cli` 使用可移植 POSIX 软链解析（兼容 Linux 与 macOS），同包提供 `bin/legado-cli.cmd` 供 Windows 使用（当前自动化回归在 Linux 实测通过；macOS 与 Windows 启动器及原生权限模型待对应真机实测）。
- **源码构建期**：需要 Git、POSIX shell 和 **JDK 21**（`LEGADO_JDK` 优先于 `JAVA_HOME`）。首次构建会下载 Gradle 与 Maven 依赖；已有缓存时可加 `--offline`。JDK 21 的 SecurityManager 弃用警告来自网络保护层，输出在 stderr；不能直接换成 JDK 24+。

- **Runtime (prebuilt release)**: requires only a **Java 21 JRE** (no `javac`, `gradle/jdk.sh`, `gradlew`, `.git`, or `upstream/legado`). `bin/legado-cli` uses portable POSIX symlink resolution (Linux and macOS); `bin/legado-cli.cmd` is bundled for Windows (automated verification runs on Linux; native macOS/Windows runs remain pending on real hardware).
- **Source build**: requires Git, a POSIX shell and **JDK 21** (`LEGADO_JDK` overrides `JAVA_HOME`). Use Gradle `--offline` once cached. JDK 21 SecurityManager warnings on stderr are expected; JDK 24+ is not a drop-in replacement.

```sh
git clone --recurse-submodules https://github.com/jiwangyihao/legado-cli.git
cd legado-cli
git submodule update --init
./gradlew --console=plain installDist
./bin/legado-cli --version
./bin/legado-cli replay examples/probe.json --pretty
```

### 预构建打包与 SHA-256 安装校验 / Prebuilt packaging & SHA-256 install

```sh
scripts/package-release.sh v0.1.1
# 产出 / Produces: dist/legado-cli-v0.1.1.tar.gz + dist/SHA256SUMS.txt (gitignored)
```

`install.sh` 先在独立临时目录下载发行包与 `SHA256SUMS.txt` 并强制执行 SHA-256 校验；校验失败立即中止退出非零，绝不破坏既有安装。`.github/workflows/release.yml` 在推送 `v*` tag 时走单一通道自动构建、打包并幂等上传 Release 资产（`legado-cli-<tag>.tar.gz`、`SHA256SUMS.txt`、`install.sh`）。

`install.sh` downloads and verifies `SHA256SUMS.txt` inside a temporary directory before atomically replacing `$LEGADO_INSTALL_DIR` and updating `$LEGADO_BIN_DIR/legado-cli`; a checksum mismatch aborts without touching any existing installation. `.github/workflows/release.yml` builds, packages, and idempotently publishes assets on `v*` tag pushes.

## 规则来源 / Rule engine

[Gradle 配置](../build.gradle) 使用 Gradle 8.11.1、Kotlin 2.3.10，通过 `sourceSets` 直接编译 [Legado-E 固定提交](https://github.com/Luoyacheng/legado-E/tree/8b87c5aba4df91c39a3a0939a68a1180b9f2ee1c) 的 Rhino 适配、AnalyzeRule、AnalyzeUrl、WebBook、QueryTTF、CookieStore 等。平台层适配 Android 服务、存储与浏览器，字段追踪观察实际求值，不为调试重跑规则。发行包 `NOTICE.txt` 按 GPL-3.0 §6(d) 提供同版本完整对应源码获取方式（`git clone --branch <tag> --recurse-submodules`，因 GitHub 自动源码归档不含子模块）。不要在 `upstream/legado` 内构建或改源码。

Gradle compiles selected sources directly from the pinned submodule. Platform adapters supply storage, browser and Android-facing interfaces. Field tracing observes actual evaluations without rerunning scripts. Release tarballs include `NOTICE.txt` with GPL-3.0 §6(d) corresponding source instructions (`git clone --branch <tag> --recurse-submodules`, as GitHub's automatic source archives omit submodules). Keep builds and edits outside `upstream/legado`.
## 浏览器 / Optional browser

WebView 桥接器直接自动发现系统已安装的完整 Chrome / Chromium / Edge（按 `LEGADO_CHROMIUM` → Linux/macOS/Windows 常见浏览器路径 → Playwright 缓存顺序），不再强制依赖 Bubblewrap（`bwrap`）。Linux/macOS 通过 `--remote-debugging-pipe` 管道传输 CDP；Windows 直接启动系统浏览器（无 `/bin/sh`），改用 `--remote-debugging-port=0` 经 `DevToolsActivePort` 连接本机 `127.0.0.1` 纯标准库 WebSocket，以 `CREATE_NEW_PROCESS_GROUP` + `taskkill /F /T` 清理进程树，并支持 `LEGADO_PYTHON` 优先发现非 `WindowsApps` 空壳的 Python 3（同包附带 `webview-bridge/bin/legado-webview-bridge.cmd`）。所有平台统一按 `time.monotonic()` deadline 计时；浏览器使用独立 `0700`/私有临时 `--user-data-dir` 与内置沙箱，绝不以 `root` 静默加 `--no-sandbox`。

The WebView bridge auto-discovers an installed full Chrome, Chromium or Edge binary (`LEGADO_CHROMIUM` first, then standard Linux/macOS/Windows locations, then Playwright cache) with no mandatory Bubblewrap (`bwrap`) dependency. Linux/macOS use `--remote-debugging-pipe`; Windows launches the browser directly (no `/bin/sh`) via `--remote-debugging-port=0` and a stdlib loopback WebSocket using `DevToolsActivePort`, cleans up with `CREATE_NEW_PROCESS_GROUP` + `taskkill /F /T`, prefers `LEGADO_PYTHON` or a verified non-`WindowsApps` Python 3 binary (with `webview-bridge/bin/legado-webview-bridge.cmd` bundled), and enforces timeouts via monotonic deadlines across all OSes. Each run uses a disposable private `--user-data-dir` with the browser's built-in sandbox enabled.

```sh
printf '%s\n' '{"op":"health","mode":"offline"}' | webview-bridge/bin/legado-webview-bridge
```

预期 / Expect: `ok=true`, `diagnostics.headless=false`, `diagnostics.admittedRequests=0`.

- **被动浏览器环境 JS 等待（`offline` 与 `--live` 一致）**：遇 `_cf_chl_opt`、`Just a moment...`、`no-js`、`somework` 等被动等待页时，非 `--no-cookies` 模式下允许标准非 headless 浏览器（Linux 非交互按需使用 `Xvfb`）自然加载等待通过并同步 Cookie；若等待窗口结束仍滞留，不执行 `webJs` 并回报 `CHALLENGE_REQUIRED`。
- **显式人工交互验证（`--interactive-browser` + `--session-state`）**：默认关闭且与 `--no-cookies` 互斥。启用后遇交互式验证码/登录墙或书源调用 `java.startBrowserAwait(...)` 时，检查真实用户交互桌面（Linux 须存在真实 `$DISPLAY` 或 `$WAYLAND_DISPLAY` 套接字，内部私启 `Xvfb` 不算用户桌面），无桌面严格报 `NO_DESKTOP_DISPLAY`（退出 6）绝不静默回退；有桌面时打开可见浏览器窗口等待人工完成验证（零自动点击/解题），关闭窗口或超时返回失败且绝不覆写既有 `0600` `--session-state`；通过后原子保存 `0600` Cookie 与有效 UA 供后续独立 CLI 复用。离线自动化测试仅使用本地回环 Mock 与受控测试显示，不等同于真实桌面人工验收。

- **Passive JS wait (unified across `offline` and `--live`)**: passive environment pages (`_cf_chl_opt`, `Just a moment...`, `no-js`, `somework`) load naturally in a standard headed browser (using `Xvfb` on headless Linux for non-interactive runs) with every hop admitted against the shared budget; stuck pages abort with `CHALLENGE_REQUIRED` without running `webJs`.
- **Explicit manual verification (`--interactive-browser` + `--session-state`)**: opt-in and mutually exclusive with `--no-cookies`. On interactive captchas/login walls or `java.startBrowserAwait(...)`, requires a real interactive desktop display (otherwise exits `6` with `NO_DESKTOP_DISPLAY`, never falling back to private `Xvfb`). Window close or timeout fails without modifying any existing `0600` session file; passing verification atomically persists `0600` cookies and effective UA for subsequent CLI runs. Headless loopback tests do not replace real desktop acceptance.
## 同机阅读 App 调试 / Remote Legado Web Service (`--legado-web`)

```sh
legado-cli remote-debug source.json --legado-web http://127.0.0.1:1122 --query "已知书名" [--ws-port 1123] [--timeout-ms 30000] [--keep-saved]
```

- 探活 `GET /getBookSources`（宽容解析 NanoHTTPD `text/html` 中的 `ReturnData` JSON；空列表仍识别为在线）；
- 先 `GET /getBookSource?url=...` 备份既有书源到私有 `0600` 临时文件，再 `POST /saveBookSource` 写入候选书源并核查 `isSuccess == true`；
- 串行连接 `ws://<host>:<port+1>/bookSourceDebug` 发送 `{"tag": bookSourceUrl, "key": query}`，带客户端超时防止未知 `tag` 静默挂起，严格按四阶段日志（搜索/发现命中、详情、目录条数、非空正文）判绿，绝不凭 WS close code `1000` 误判成功；
- `finally` 自动回滚（原有源走 `/saveBookSource` 恢复，新增源走 `/deleteBookSources` 清理；仅 `--keep-saved` 保留）。**安全红线**：阅读 App Web 服务无鉴权且监听通配地址，仅在可信局域网临时开启，调完即关。

- Probes `GET /getBookSources` (leniently parsing `ReturnData` JSON from NanoHTTPD's `text/html` response; empty list still counts as online), backs up any existing source via `GET /getBookSource` into a private `0600` temp file before `POST /saveBookSource`, streams serialized `ws://<host>:<port+1>/bookSourceDebug` with client timeout and strict 4-stage log verification (never trusting WS close code `1000` alone), and automatically rolls back in `finally` unless `--keep-saved` is passed. Enable Legado Web Service only on a trusted LAN and disable it immediately after debugging.

## 安全与诊断 / Safety and diagnostics

- 只执行可信规则。ClassShutter 和网络检查不是恶意脚本沙箱。`--live` 须单独授权；`--allow-high-risk` 只解除高风险源入口限制，不能解除挑战、登录墙、请求预算或限速。不要自动点击、刷新或绕过验证。
- 默认间隔 1500 ms（下限 500）、请求 10 次、跳转 5 次、超时 15000 ms。实际采样应更保守。主请求、每次跳转、JS、浏览器资源共享预算。实网使用 `~/.local/state/legado-cli/locks`（Windows 为 `%LOCALAPPDATA%\legado-cli\locks`）中按主机哈希区分的跨进程锁；离线不访问此目录。
- 默认进程内会话。显式 `--session-state` 按模式和源隔离，成功后原子替换私有明文文件（POSIX `0600` / Windows ACL 限属主）。书源 `header` 中的空 `"Cookie": ""` 占位键会被剥离并交由 `--session-state` 接管，真实非空内联 Cookie/Authorization 仍严格以 `INLINE_CREDENTIALS`（退出 `4`）拦截且零明文泄露。`--cred-file` 同样要求私有权限，接受 `headers` 和 `loginInfo` 字符串映射；另支持 `LEGADO_CLI_CRED_` 环境变量。不要把真实凭据写入书源、夹具、日志或版本库。
- `--no-cookies` 不加载会话或凭据，移除敏感请求头，禁止回送 Cookie 和 WebView 加载，与 `--cred-file`、`--session-state` 冲突。它不能过滤恶意脚本自行编码的正文。

Run only trusted rules. ClassShutter and transport checks are not a hostile-code sandbox. Require explicit permission for `--live`. `--allow-high-risk` only changes the source entry gate. Stop on login, verification or throttling. Never automate a challenge. The defaults are 1500 ms between requests (minimum 500), 10 requests, 5 redirects and 15000 ms timeout. Redirects, script calls and browser resources count against the same budget. Live requests use per-host cross-process locks; offline runs do not touch them.

State is ephemeral by default. Explicit session files are private plaintext, scoped by mode and source, mode 0600 and atomically replaced on success. Protect `--cred-file` the same way. `--no-cookies` disables credential and session loading, strips sensitive headers and refuses browser loads. It cannot protect against deliberate encoding by scripts. Never store real credentials in fixtures or logs.

业务命令的 stdout 是单个 JSON。查看 `diagnostics`、`budget`、`stages[].requests` 和 `stages[].steps[]`；流程与退出码见 [Skill](../skills/legado-cli/SKILL.md)。不要把请求摘要当成原始网页。 / Business commands emit one JSON document. A request summary is not a response snapshot. See the Skill for field tracing and exit codes.

## 回归 / Regression checks

| 命令 / Command | 覆盖 / Coverage |
|---|---|
| `./gradlew --console=plain installDist origins test` | 上游源码与类文件映射、Rhino、选择器、合成字体 / Source provenance, Rhino, selectors, synthetic TrueType |
| `python3 -B -m unittest -v tests.test_cli` | 选源、断点、限速、匿名、会话 / Selection, breakpoints, limits, privacy, sessions |
| `python3 -B -m unittest -v tests.test_webview` | 真浏览器联调、预算、受限响应 / Browser integration, admission and restrictions |
| `python3 -B webview-bridge/tests/offline.py` | 设备特征、请求顺序、资源清理 / Device profile, request ordering and cleanup |

测试只用合成输入和回环 HTTP。可选差分命令 `python3 -B tests/diff.py "$SOURCES" "$TS_CLI" "$PR_SNAPSHOTS" "$OUT"` 需要独立准备的 12 源输入、已安装依赖的 Bun 基线、含 `base/`、`head/`、`fx/` 的快照及私有输出目录，不是安装步骤。

Tests use synthetic data and loopback HTTP. The optional differential harness needs the separate 12-source set, an installed Bun baseline, snapshots under `base/`, `head/`, `fx/`, and a private output directory. It is not required for installation.

[GPL-3.0](../LICENSE) · [Luoyacheng/legado](https://github.com/Luoyacheng/legado). 保留上游文件级许可，包括部分 Rhino 适配文件的 GPL-2.0-only 加 Classpath 例外。Upstream file-specific notices remain in force, including GPL-2.0-only with the Classpath exception on some Rhino adapter files.
