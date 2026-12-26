
# legado-cli · [English](README.en.md)

让 AI 编程助手帮你写 Legado 书源、修失效书源，自动测试**搜索 → 详情 → 目录 → 正文**，不用开手机模拟器。

## 1. 一行命令安装 Skill

```sh
npx skills add jiwangyihao/legado-cli
```
**这一步只装教 AI 写、修书源的 Skill，不装命令行工具，也不拉取子模块。** 要让 AI 自动跑测试，再执行下面第 2 步的一行安装命令。

| 你的助手 | 在上面命令末尾加 | 或把整个 `skills/legado-cli/` 复制到 |
|---|---|---|
| Claude Code | `-a claude-code` | `~/.claude/skills/` |
| Codex | `-a codex` | `~/.agents/skills/` |
| Cursor | `-a cursor` | 项目内 `.cursor/skills/` |
| Antigravity | `-a antigravity` | 项目内 `.agents/skills/` |
| OpenClaw | `-a openclaw` | `~/.openclaw/skills/` |
| OMP | 手动复制或软链 | `~/.omp/agent/skills/` |

## 2. 一行安装预构建自测工具（仅需 Java 21 运行时）
```sh
curl -fsSL https://github.com/jiwangyihao/legado-cli/releases/latest/download/install.sh | sh
```
无需 `git clone`、无需拉取子模块、无需 Gradle，也不强制依赖 Bubblewrap（`bwrap`）。脚本会自动校验 `SHA256SUMS.txt`，安装到 `~/.local/lib/legado-cli` 并软链 `~/.local/bin/legado-cli`（同包附带 Windows `bin/legado-cli.cmd`；可选 WebView 自动发现本机已安装的 Chrome / Chromium / Edge）。需要从源码编译时见[开发指南](docs/DEVELOPMENT.md)。

**在助手里新开对话，直接发一句：**
- 用 legado-cli 排查 `esjzone.json` 为什么搜不到书。先用我给的页面离线复现，只改出错的规则，再验证搜索到正文。
- 按我提供的 `example.com` 页面样本写一个 Legado 书源，跑通四步自测，告诉我首章有没有丢段。

## 怎么知道装好了？

**看助手。** 运行 `npx` 需要 Node.js。按提示选择助手和安装范围；如果只装到当前项目，请在该项目里新开对话。找不到 Skill 时，检查目标目录下是否有 `legado-cli/SKILL.md` 和 `legado-cli/references/`，不要只复制一个文件。安装目录随客户端版本而异，参见[安装器支持列表](https://github.com/vercel-labs/skills/blob/main/docs/agents.md)。

**看终端。** 运行只需 Java 21 运行时（JRE 21，无需 JDK/Gradle）。在任意目录运行：

```sh
export PATH="$HOME/.local/bin:$PATH"
legado-cli --version
legado-cli replay "$HOME/.local/lib/legado-cli/examples/probe.json" --skip-explore --pretty
```

看到 `legado-cli 0.2.0`、`"ok": true`，并在结果里找到书名 `River`、首章 `Upstream` 和正文 `The river starts here.`，就跑通了。这个示例不访问书站。

`export PATH` 只对当前终端和从它启动的程序生效。若 AI 说找不到命令，请把 `$HOME/.local/bin` 加入 shell 配置或助手环境的 PATH，重启助手后再试。

## 长期阅读器（源码版 0.2.0）

在仓库根目录用测试夹具演练，第二步填入返回的 `data.bookId`。普通书源换成自己的 JSON，书源数组用 `--source-index` 等选一项。

```sh
legado-cli shelf add examples/probe.json --book-url /book --name River
export ID=...  # data.bookId
legado-cli cache sync --book-id "$ID" --fixture examples/probe.json
legado-cli read --book-id "$ID" --offline --chapter 1 --pretty
legado-cli export --book-id "$ID" --offline --range 1- --format epub --output River.epub
```

- `shelf list` 列表；`shelf show|remove|progress --book-id ID` 查看、移除或更新进度（`progress` 加 `--chapter N [--offset N]`）。`read` 默认续读并返回整章和偏移，`--next` / `--prev` 跳卷。
- `cache sync|status|clear --book-id ID` 同步、统计或清正文。同步需 `--fixture FILE` 或获授权的 `--live`，可用 `--range 1-5` 分批；`--offline` 只检查本地。`export` 支持 `txt|md|epub`，默认仅读缓存；`--fetch-missing` 配合夹具或实网补缺。章号、范围和 `missingChapters` 从 1 起含卷，`index`、`chapterIndex` 与目录差异从 0 起。缺章仍导出标题；离线阅读报 `CHAPTER_NOT_CACHED`，缺目录报 `TOC_NOT_CACHED`。
- `auth login source.json --account work --cred-file private.json` 导入私有文件的 `headers`（不保存 loginInfo 密码），或获授权后改用 `--live --interactive-browser` 人工登录。`refresh` 同样提供新输入；`auth status|logout source.json --account work` 看状态或删除，`auth list` 列出摘要。状态仅估计本地有效期，可加 `--max-age-sec N`。同步时使用相同账号标签；`--no-cookies` 不加载 profile。
- 存储顺序：`--home DIR`、`LEGADO_CLI_HOME`、`~/.local/share/legado-cli`。目录 0700，文件 0600，未加密；不同信任域、账号的书架和夹具应使用独立目录。只执行可信源，遇登录墙、验证码、限流或预算耗尽停止，不自动重试。

## 给 AI 哪些材料？

提供书源 JSON、一本确认收录的书名、出错步骤和脱敏的页面样本。例如：「目录应有 80 章，实际只有第一页 20 章；这是前两页和末页的 HTML。」不要发送 Cookie、账号或密码。桌面端默认先离线测试，被动浏览器等待可在标准浏览器中自然通过，遇图片验证码或登录墙可显式加 `--interactive-browser --session-state` 人工完成后以 `0600` 复用会话；Android（DSH Go）或可信局域网也可用 `legado-cli remote-debug <source.json> --legado-web http://127.0.0.1:1122 --query <书名>` 直连阅读 App Web 服务自动备份、串行四阶段调试并回滚（调完请关闭 Web 服务）。

[书源编写与排错指南](skills/legado-cli/SKILL.md) · [开发指南：源码构建、浏览器、测试与安全](docs/DEVELOPMENT.md)

本项目采用 [GPL-3.0](LICENSE)。感谢 [Luoyacheng/legado](https://github.com/Luoyacheng/legado) 和 [Legado-E](https://github.com/Luoyacheng/legado-E) 的维护者。
