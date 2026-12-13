# 开发指南 / Development guide

[中文快速安装](../README.md) · [English quick start](../README.en.md) · [书源实战 Skill](../skills/legado-cli/SKILL.md)

## 构建与更新 / Build and update

以下命令在 `legado-cli` 仓库根目录执行，不是在安装后的 Skill 目录。需要 Linux、Git、POSIX shell、GNU `readlink` 和 JDK 21。首次构建会下载 Gradle 与 Maven 依赖；已有缓存时可加 `--offline`。`LEGADO_JDK` 优先于 `JAVA_HOME`，两者都应指向 JDK 根目录。JDK 21 的 SecurityManager 弃用警告来自网络保护层，输出在 stderr；不能直接换成 JDK 25。

Run these commands in the repository root, not an installed Skill directory. Use Linux, Git, a POSIX shell, GNU `readlink` and JDK 21. Set `LEGADO_JDK` or `JAVA_HOME` (in that order) to a JDK home. The first build fetches dependencies; use Gradle `--offline` once cached. JDK 21 SecurityManager warnings on stderr are expected. JDK 25 is not a drop-in replacement.

```sh
git submodule update --init
./gradlew --console=plain installDist
./bin/legado-cli --version
./bin/legado-cli replay examples/probe.json --pretty
```

`bin/legado-cli` 解析软链、装载规则观察探针并找到浏览器桥接器。更新源码后重跑 `installDist`。长期使用时，可在 PATH 已包含的目录创建软链；同名命令存在时先检查来源，不要覆盖。

The launcher resolves symlinks, loads the rule probe and locates the browser bridge. Rebuild with `installDist` after changes. To keep it on PATH, choose a directory already on PATH or add one in your shell configuration. Inspect any existing command first. For example:

```sh
mkdir -p "$HOME/.local/bin"
ln -s "$PWD/bin/legado-cli" "$HOME/.local/bin/legado-cli"
export PATH="$HOME/.local/bin:$PATH"
type -a legado-cli
readlink -f "$(command -v legado-cli)"
```

## 规则来源 / Rule engine

[Gradle 配置](../build.gradle) 使用 Gradle 8.11.1、Kotlin 2.3.10，通过 `sourceSets` 直接编译 [Legado-E 固定提交](https://github.com/Luoyacheng/legado-E/tree/8b87c5aba4df91c39a3a0939a68a1180b9f2ee1c) 的 Rhino 适配、AnalyzeRule、AnalyzeUrl、WebBook、QueryTTF、CookieStore 等。平台层适配 Android 服务、存储与浏览器，字段追踪观察实际求值，不为调试重跑规则。`git submodule update --init` 复现父仓指针，不是升级到最新。不要在 `upstream/legado` 内构建或改源码。升级需明确选择版本，审查许可和差分后提交新 gitlink。

Gradle compiles selected sources directly from the pinned submodule. Platform adapters supply storage, browser and Android-facing interfaces. Field tracing observes actual evaluations without rerunning scripts. `git submodule update --init` restores the pinned commit, not the latest branch tip. Keep builds and edits outside `upstream/legado`. Review licensing and replay differences before committing a new gitlink.

## 浏览器 / Optional browser

安装完整 Chromium 发行包、Python 3、Bubblewrap、Xvfb、xauth、字体和浏览器运行库。`LEGADO_CHROMIUM` 指向发行目录中的 `chrome` 可执行文件。Linux 需支持非特权用户命名空间；以 root 启动桥接器还需要支持 `os.unshare` 的系统 Python 与私有挂载权限。浏览器本身以非 root 身份在隔离环境运行；不要通过关闭隔离来消除启动错误。

Install a full Chromium distribution, Python 3, Bubblewrap, Xvfb, xauth, fonts and browser dependencies. Set `LEGADO_CHROMIUM` to the absolute path of the `chrome` executable. Linux must support unprivileged user namespaces. Starting the bridge as root also needs system Python with `os.unshare` and private mount support. Keep the mandatory outer sandbox enabled.

```sh
printf '%s\n' '{"op":"health","mode":"offline"}' | webview-bridge/bin/legado-webview-bridge
```

预期 / Expect: `ok=true`, `diagnostics.headless=false`, `diagnostics.admittedRequests=0`.

Xvfb 提供显示，Bubblewrap 隔离非 root 浏览器与宿主网络。桥接器通过管道接收浏览器事件，实际网络请求逐个向本机预算服务申请。离线浏览器只允许 `allowedOrigins` 中明确列出的回环地址；静态快照不是浏览器服务器。每次调用不共享页面缓存。桌面 Chromium 不等于 Android 真机；交互登录、播放和部分原生功能不支持。

Xvfb supplies a display. Bubblewrap isolates the non-root browser from host networking. Browser events travel over a pipe; the bridge obtains admission for each actual request. Offline browser traffic requires explicit loopback `allowedOrigins`. Response snapshots do not create a browser server. Page caches are not shared across calls. Desktop Chromium cannot establish Android device parity. Interactive authentication, media playback and some native features are unavailable.

## 安全与诊断 / Safety and diagnostics

- 只执行可信规则。ClassShutter 和网络检查不是恶意脚本沙箱。`--live` 须单独授权；`--allow-high-risk` 只解除高风险源入口限制，不能解除挑战、登录墙、请求预算或限速。不要自动点击、刷新或绕过验证。
- 默认间隔 1500 ms（下限 500）、请求 10 次、跳转 5 次、超时 15000 ms。实际采样应更保守。主请求、每次跳转、JS、浏览器资源共享预算。实网使用 `~/.local/state/legado-cli/locks` 中按主机哈希区分的跨进程锁；离线不访问此目录。
- 默认进程内会话。显式 `--session-state` 按模式和源隔离，成功后原子替换 0600 明文文件。`--cred-file` 同样要求私有权限，接受 `headers` 和 `loginInfo` 字符串映射；另支持 `LEGADO_CLI_CRED_` 环境变量。不要把真实凭据写入书源、夹具、日志或版本库。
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
