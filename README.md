# legado-cli

[English](README.en.md) · [Agent Skill](skills/legado-cli/SKILL.md) · [GPL-3.0](LICENSE)

在命令行校验、调试和回放 Legado 书源。直接编译上游规则引擎，不需要模拟器。先用离线快照检查规则，再决定是否有必要进行获授权的网络采样。

- 从单对象、数组或目录读取书源，检查字段、语法、方言、脚本调用和风险标记。
- 执行搜索、详情、目录、正文和发现。规则追踪观察真实求值，不为调试重跑脚本。
- 按需使用 Xvfb 下的完整 Chromium；主请求、重定向、JS 请求和浏览器流量共享请求预算。

使用编程助手时，将仓内 `skills/legado-cli` 目录注册到助手支持的 Skill 搜索路径，或让它直接阅读 [SKILL.md](skills/legado-cli/SKILL.md)。该工作流从离线夹具开始；加载 Skill 不授予联网权限。

## 安装

Linux，Git、POSIX shell、GNU `readlink` 和 **JDK 21**。可用 `LEGADO_JDK` 或 `JAVA_HOME` 指定 JDK 根目录，前者优先。网络兜底依赖 JDK 21 的 SecurityManager，运行时可能向 stderr 输出弃用警告；不要改用 JDK 25。Gradle 8.11.1 和 Kotlin 2.3.10 已固定。首次构建会下载 Gradle 与 Maven 依赖，已有缓存后可为 Gradle 加 `--offline`。

从仓库根目录执行。若命令已经存在，先检查其来源；不要覆盖其他工具的入口。

```sh
git submodule update --init
./gradlew --console=plain installDist
mkdir -p "$HOME/.local/bin"
ln -s "$(pwd)/bin/legado-cli" "$HOME/.local/bin/legado-cli"
export PATH="$HOME/.local/bin:$PATH"
type -a legado-cli
readlink -f "$(command -v legado-cli)"
legado-cli --version
legado-cli --help
```

软链解析真实安装路径，传入的相对文件路径仍相对当前工作目录。更新源码后重新运行 `./gradlew installDist`。请使用 `bin/legado-cli` 或它的软链，它负责装载规则探针并定位浏览器桥接器。

`git submodule update --init` 复现父仓锁定的版本，不追踪最新分支。维护者升级时须显式更新子模块、复核许可和差分、提交新 gitlink。不要在 `upstream/legado` 内构建或编辑文件。

## 第一次回放

[自包含夹具](examples/probe.json) 的域名为 `.invalid`，无需外网。默认五阶段取首本和首个非卷章，发现规则为空时回退到搜索规则。`--skip-explore` 在正文后结束，不发发现请求。

```sh
legado-cli replay examples/probe.json --pretty
legado-cli replay examples/probe.json --only-field ruleSearch.bookUrl
legado-cli replay examples/probe.json --break-at search.name
legado-cli replay examples/probe.json --skip-explore --max-requests 4
```

`--only-field` 只过滤追踪；`--break-at stage.field` 或 `--break-at stepN` 在该步后停止，返回 `data.breakpoint` 的安全快照和静态剩余字段。两者仅限离线。夹具包含 `source`、`query` 和 `responses`。响应键为绝对 URL 或 `METHOD URL`，值为正文字符串或含 `status`、`headers`、`body` 的对象，二进制用 `base64`。未命中即失败，不会切换到实网。`--fixture` 也可传含 `probe.json` 的目录。

下列示例用 `jq` 导出合成书源。私有工作目录仅用于本次练习，用完后删除其中的会话文件。

```sh
work=$(mktemp -d)
fixture="$PWD/examples/probe.json"
source="$work/source.json"
jq '.source' "$fixture" > "$source"
legado-cli validate "$source"
legado-cli inspect "$source"
legado-cli search "$source" --query River --fixture "$fixture" --session-state "$work/book.session.json"
legado-cli info "$source" --book-url /book --fixture "$fixture" --session-state "$work/book.session.json"
legado-cli toc "$source" --toc-url /chapters --fixture "$fixture"
legado-cli content "$source" --chapter-url /read/1 --fixture "$fixture"
legado-cli explore "$source" --explore-index 0 --fixture "$fixture"
legado-cli run "$source" --query River --fixture "$fixture" --skip-explore --no-cookies
```

`validate` 和 `inspect` 不执行脚本或请求网络。单源执行可选 `--source-index 0`、`--source-url URL` 或 `--source-name 名称`，数组必须唯一匹配。`--explore-url URL` 可替代发现索引。静态语法检查不能预测模板值或所有动态分支。

## WebView（按需）

需要完整 Chrome/Chromium 发行目录中的 `chrome` 可执行文件（用 `LEGADO_CHROMIUM` 指定其绝对路径）、Python 3、Bubblewrap、Xvfb、xauth、字体和 Chromium 运行库。Linux 需支持非特权用户命名空间；以 root 启动还需要支持 `os.unshare` 的系统 Python 和私有挂载权限。浏览器由非 root 用户运行在强制外层隔离环境中。不要关闭隔离来处理环境错误。

```sh
printf '%s\n' '{"op":"health","mode":"offline"}' | webview-bridge/bin/legado-webview-bridge
```

应返回 `ok: true`、`diagnostics.headless: false`、`admittedRequests: 0`。离线浏览器只放行夹具 `allowedOrigins` 明确列出的本机回环地址，普通快照不会变成浏览器网络服务。桌面 Chromium 不等于 Android 真机；每次调用不共享浏览器缓存，媒体、交互登录及部分原生能力不支持。

## 安全与输出

- 仅使用可信书源。脚本引擎、ClassShutter 与网络守卫不是恶意代码沙箱。离线回放先行；仅获明确授权后才使用 `--live`。`--allow-high-risk` 仅解除登录类或高风险源的入口限制，不能解除挑战、限速或预算限制。
- 默认 `--min-interval-ms 1500`（下限 500）、`--max-requests 10`、`--max-redirects 5`、`--timeout-ms 15000`。轻采样宜用至少 3000 ms、至多 5 次请求。按主机哈希在 `~/.local/state/legado-cli/locks` 跨进程单飞。不要并行、换源或重试来规避限制。遇登录墙、验证码、挑战、403 或 429 立即停止，不点击、不提交、不尝试绕过。
- `--no-cookies` 不加载会话与凭据，移除敏感请求头，禁止自动回送 Cookie，拒绝 WebView 页面加载。不能和 `--session-state` 或 `--cred-file` 合用。它不检查不可信脚本自行构造的任意请求正文。
- 默认内存会话。显式 `--session-state FILE` 按模式和源隔离，成功后原子替换 **0600 明文**，使用所有者私有目录。`--cred-file FILE` 同权限，使用 `headers` 和 `loginInfo` 字符串映射；也支持 `LEGADO_CLI_CRED_` 前缀的环境变量。不要把真实凭据写入书源、夹具、参数、日志或仓库。输出脱敏不能阻止恶意脚本任意编码数据。
- 业务命令 stdout 只输出一个 JSON，`--pretty` 缩进。先读 `exitCode`、`diagnostics`、`budget`，再检查 `stages[].requests` 和 `stages[].steps[]`。退出码：0 成功或命中断点，2 参数/选源，3 校验，4 门禁或限制，5 规则/传输，6 能力不支持。详见 [Skill 的诊断工作流](skills/legado-cli/SKILL.md)。

## 测试和许可

```sh
./gradlew --console=plain origins test
python3 -B -m unittest -v tests.test_cli tests.test_webview
python3 -B webview-bridge/tests/offline.py
```

`origins` 核对真实上游编译输入与类文件；测试使用合成字体、快照和回环 HTTP。可选的 `python3 -B tests/diff.py "$SOURCES" "$TS_CLI" "$PR_SNAPSHOTS" "$OUT"` 需要独立配置的 12 源输入、已装依赖的 Bun 对照工具、`base/`、`head/`、`fx/` 快照和私有输出目录，不是安装前提。

本项目采用 [GPL-3.0](LICENSE)。感谢 [Luoyacheng/legado](https://github.com/Luoyacheng/legado) 与 [Legado-E](https://github.com/Luoyacheng/legado-E) 维护者。`upstream/legado` 固定为 `8b87c5aba4df91c39a3a0939a68a1180b9f2ee1c`；直接使用 Rhino、AnalyzeRule、AnalyzeUrl、WebBook、QueryTTF 和 CookieStore 等实现。保留上游各文件的版权及许可，包括部分 Rhino 适配文件的 GPL-2.0-only 加 Classpath 例外。
