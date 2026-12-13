# legado-cli · [简体中文](README.md)

Ask your AI coding assistant to write or repair Legado book sources and test **search → book details → chapter list → chapter text** without a phone emulator.

## 1. Install the Skill with one command

```sh
npx skills add jiwangyihao/legado-cli
```
**This installs only the Skill that teaches your assistant to write and fix sources.** It does not install the CLI or fetch submodules. To let the assistant run tests, use the three lines in step 2.

| Assistant | Append to the command above | Or copy the entire `skills/legado-cli/` folder into |
|---|---|---|
| Claude Code | `-a claude-code` | `~/.claude/skills/` |
| Codex | `-a codex` | `~/.agents/skills/` |
| Cursor | `-a cursor` | `.cursor/skills/` in your project |
| Antigravity | `-a antigravity` | `.agents/skills/` in your project |
| OpenClaw | `-a openclaw` | `~/.openclaw/skills/` |
| OMP | Copy or symlink manually | `~/.omp/agent/skills/` |

## 2. Install the test tool (Linux)
```sh
git clone --recurse-submodules https://github.com/jiwangyihao/legado-cli.git
cd legado-cli && ./gradlew installDist
export PATH="$PWD/bin:$PATH"
```

**Start a new chat and try one of these prompts:**
- Use legado-cli to find out why `esjzone.json` returns no books. Reproduce it offline with my sample pages, change only the broken rule and test through chapter text.
- Write a Legado source from my `example.com` page samples. Test all four steps and check the first chapter for missing paragraphs.

## Did it work?

**In your assistant:** `npx` requires Node.js. Choose the assistant and installation scope when prompted. If you installed just for one project, start the chat in that project. For manual installs, check that the destination contains both `legado-cli/SKILL.md` and `legado-cli/references/`. Client versions differ; see the [installer’s agent list](https://github.com/vercel-labs/skills/blob/main/docs/agents.md).

**In the terminal:** the build requires Git and JDK 21. From the `legado-cli` directory you just cloned, run:

```sh
legado-cli --version
legado-cli replay examples/probe.json --skip-explore --pretty
```

Look for `legado-cli 0.1.0`, `"ok": true`, the book `River`, the first chapter `Upstream` and the text `The river starts here.` This example never contacts a book site.

`export PATH` applies only to this shell and its child processes. If your assistant cannot find the command, launch it from this terminal or add the checkout’s `bin` directory to the assistant’s PATH and restart it.

## What should I give my assistant?

Provide source JSON, a title known to be in the catalogue, the failing step and sanitized page samples. For example: “I expect 80 chapters but only see the first 20. Here’s the HTML from the first two pages and the last page.” Never share cookies, account details or passwords. Start offline; passive browser JS wait pages resolve naturally in a standard browser, while interactive captchas and login walls stop by default unless you opt into `--interactive-browser --session-state` on a real desktop to persist a `0600` session.

[Source writing and troubleshooting guide](skills/legado-cli/SKILL.md) · [Development: build, browser, tests and safety](docs/DEVELOPMENT.md)

Licensed under [GPL-3.0](LICENSE). Thanks to the maintainers of [Luoyacheng/legado](https://github.com/Luoyacheng/legado) and [Legado-E](https://github.com/Luoyacheng/legado-E).
