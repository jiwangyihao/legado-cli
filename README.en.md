
# legado-cli · [简体中文](README.md)

Ask your AI coding assistant to write or repair Legado book sources and test **search → book details → chapter list → chapter text** without a phone emulator.

## 1. Install the Skill with one command

```sh
npx skills add jiwangyihao/legado-cli
```
**This installs only the Skill that teaches your assistant to write and fix sources.** It does not install the CLI or fetch submodules. To let the assistant run tests, run the one-line prebuilt installer in step 2.

| Assistant | Append to the command above | Or copy the entire `skills/legado-cli/` folder into |
|---|---|---|
| Claude Code | `-a claude-code` | `~/.claude/skills/` |
| Codex | `-a codex` | `~/.agents/skills/` |
| Cursor | `-a cursor` | `.cursor/skills/` in your project |
| Antigravity | `-a antigravity` | `.agents/skills/` in your project |
| OpenClaw | `-a openclaw` | `~/.openclaw/skills/` |
| OMP | Copy or symlink manually | `~/.omp/agent/skills/` |

## 2. Install the prebuilt CLI in one line (Java 21 runtime only)
```sh
curl -fsSL https://github.com/jiwangyihao/legado-cli/releases/latest/download/install.sh | sh
```
No `git clone`, no submodules, no Gradle, and no Bubblewrap (`bwrap`) required. The installer verifies `SHA256SUMS.txt`, unpacks to `~/.local/lib/legado-cli`, and symlinks `~/.local/bin/legado-cli` (the release archive also includes `bin/legado-cli.cmd` for Windows; optional WebView auto-discovers installed Chrome, Chromium or Edge). For source builds, see the [Development guide](docs/DEVELOPMENT.md).

**Start a new chat and try one of these prompts:**
- Use legado-cli to find out why `esjzone.json` returns no books. Reproduce it offline with my sample pages, change only the broken rule and test through chapter text.
- Write a Legado source from my `example.com` page samples. Test all four steps and check the first chapter for missing paragraphs.

## Did it work?

**In your assistant:** `npx` requires Node.js. Choose the assistant and installation scope when prompted. If you installed just for one project, start the chat in that project. For manual installs, check that the destination contains both `legado-cli/SKILL.md` and `legado-cli/references/`. Client versions differ; see the [installer’s agent list](https://github.com/vercel-labs/skills/blob/main/docs/agents.md).

**In the terminal:** running requires only a Java 21 runtime (JRE 21 — no JDK or Gradle). From any directory, run:

```sh
export PATH="$HOME/.local/bin:$PATH"
legado-cli --version
legado-cli replay "$HOME/.local/lib/legado-cli/examples/probe.json" --skip-explore --pretty
```

Look for `legado-cli 0.2.0`, `"ok": true`, the book `River`, the first chapter `Upstream` and the text `The river starts here.` This example never contacts a book site.

`export PATH` applies only to this shell and its child processes. If your assistant cannot find the command, add `$HOME/.local/bin` to your shell profile or assistant PATH and restart it.

## Persistent reader (source build 0.2.0)

From the repository root, replace `...` with `data.bookId`. For a regular source use its JSON instead of the probe; select one entry with e.g. `--source-index`.

```sh
legado-cli shelf add examples/probe.json --book-url /book --name River
export ID=...  # data.bookId
legado-cli cache sync --book-id "$ID" --fixture examples/probe.json
legado-cli read --book-id "$ID" --offline --chapter 1 --pretty
legado-cli export --book-id "$ID" --offline --range 1- --format epub --output River.epub
```

- `shelf list` or `shelf show|remove|progress --book-id ID` (`progress` takes `--chapter N [--offset N]`). `read` resumes with full chapter and offset; `--next` / `--prev` skip volumes.
- `cache sync|status|clear --book-id ID` updates, counts or clears bodies. Sync with `--fixture FILE` or authorized `--live`, optionally in batches (`--range 1-5`); `--offline` only checks local data. `export` accepts `txt|md|epub`; use `--fetch-missing` with a fixture or live opt-in to fill gaps. Chapter numbers, ranges and `missingChapters` start at 1 including volumes; `index`, `chapterIndex` and TOC diffs start at 0. Missing chapters retain headings. Offline reads report `TOC_NOT_CACHED` or `CHAPTER_NOT_CACHED`.
- `auth login source.json --account work --cred-file private.json` imports private `headers`, not loginInfo passwords. Alternatively use authorized `--live --interactive-browser` for manual login. `refresh` takes fresh input too. Use `auth status|logout source.json --account work` or `auth list`. Local expiry estimates (`--max-age-sec N`) are not server verification. Sync with the same label; `--no-cookies` skips profiles.
- Storage: `--home DIR`, then `LEGADO_CLI_HOME`, then `~/.local/share/legado-cli`. Private plaintext (0700 directories, 0600 files); isolate shelves and fixtures by account and trust level with separate homes. Only run trusted sources. Stop on login walls, challenges, rate limits or exhausted budgets.

## What should I give my assistant?

Provide source JSON, a title known to be in the catalogue, the failing step and sanitized page samples. For example: “I expect 80 chapters but only see the first 20. Here’s the HTML from the first two pages and the last page.” Never share cookies, account details or passwords. On desktop, start offline; passive browser JS wait pages resolve naturally, while interactive captchas and login walls stop by default unless you opt into `--interactive-browser --session-state` to persist a private `0600` session. On Android (DSH Go) or a trusted LAN, you can also run `legado-cli remote-debug <source.json> --legado-web http://127.0.0.1:1122 --query <title>` against Legado App's Web Service with automatic backup, serialized four-stage verification and rollback (turn off Web Service once finished).

[Source writing and troubleshooting guide](skills/legado-cli/SKILL.md) · [Development: source build, browser, tests and safety](docs/DEVELOPMENT.md)

Licensed under [GPL-3.0](LICENSE). Thanks to the maintainers of [Luoyacheng/legado](https://github.com/Luoyacheng/legado) and [Legado-E](https://github.com/Luoyacheng/legado-E).
