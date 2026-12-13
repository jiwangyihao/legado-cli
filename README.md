# legado-cli · [English](README.en.md)

让 AI 编程助手帮你写 Legado 书源、修失效书源，自动测试**搜索 → 详情 → 目录 → 正文**，不用开手机模拟器。

## 1. 一行命令安装 Skill

```sh
npx skills add jiwangyihao/legado-cli
```
**这一步只装教 AI 写、修书源的 Skill，不装命令行工具，也不拉取子模块。** 要让 AI 自动跑测试，再执行下面第 2 步的三行命令。

| 你的助手 | 在上面命令末尾加 | 或把整个 `skills/legado-cli/` 复制到 |
|---|---|---|
| Claude Code | `-a claude-code` | `~/.claude/skills/` |
| Codex | `-a codex` | `~/.agents/skills/` |
| Cursor | `-a cursor` | 项目内 `.cursor/skills/` |
| Antigravity | `-a antigravity` | 项目内 `.agents/skills/` |
| OpenClaw | `-a openclaw` | `~/.openclaw/skills/` |
| OMP | 手动复制或软链 | `~/.omp/agent/skills/` |

## 2. 装好自测工具（Linux）
```sh
git clone --recurse-submodules https://github.com/jiwangyihao/legado-cli.git
cd legado-cli && ./gradlew installDist
export PATH="$PWD/bin:$PATH"
```

**在助手里新开对话，直接发一句：**
- 用 legado-cli 排查 `esjzone.json` 为什么搜不到书。先用我给的页面离线复现，只改出错的规则，再验证搜索到正文。
- 按我提供的 `example.com` 页面样本写一个 Legado 书源，跑通四步自测，告诉我首章有没有丢段。

## 怎么知道装好了？

**看助手。** 运行 `npx` 需要 Node.js。按提示选择助手和安装范围；如果只装到当前项目，请在该项目里新开对话。找不到 Skill 时，检查目标目录下是否有 `legado-cli/SKILL.md` 和 `legado-cli/references/`，不要只复制一个文件。安装目录随客户端版本而异，参见[安装器支持列表](https://github.com/vercel-labs/skills/blob/main/docs/agents.md)。

**看终端。** 构建需要 Git 和 JDK 21。在刚才克隆的 `legado-cli` 目录运行：

```sh
legado-cli --version
legado-cli replay examples/probe.json --skip-explore --pretty
```

看到 `legado-cli 0.1.0`、`"ok": true`，并在结果里找到书名 `River`、首章 `Upstream` 和正文 `The river starts here.`，就跑通了。这个示例不访问书站。

`export PATH` 只对当前终端和从它启动的程序生效。若 AI 说找不到命令，请从这个终端启动助手，或把仓库的 `bin` 目录加入助手环境的 PATH，重启助手后再试。

## 给 AI 哪些材料？

提供书源 JSON、一本确认收录的书名、出错步骤和脱敏的页面样本。例如：「目录应有 80 章，实际只有第一页 20 章；这是前两页和末页的 HTML。」不要发送 Cookie、账号或密码。默认先离线测试；被动浏览器环境 JS 等待可在标准浏览器中自然通过，遇图片验证码或登录墙默认即停，桌面环境可显式加 `--interactive-browser --session-state` 人工完成后以 `0600` 复用会话。

[书源编写与排错指南](skills/legado-cli/SKILL.md) · [开发指南：构建、浏览器、测试与安全](docs/DEVELOPMENT.md)

本项目采用 [GPL-3.0](LICENSE)。感谢 [Luoyacheng/legado](https://github.com/Luoyacheng/legado) 和 [Legado-E](https://github.com/Luoyacheng/legado-E) 的维护者。
