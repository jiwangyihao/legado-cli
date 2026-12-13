# legado-cli

[简体中文](README.md) · [Agent Skill](skills/legado-cli/SKILL.md) · [GPL-3.0](LICENSE)

Validate, debug and replay Legado book sources from the command line. The CLI compiles upstream rule code directly and needs no emulator. Start with local snapshots before considering an authorized live sample.

- Inspect source objects, arrays and directories for field coverage, dialects, syntax, script calls and risk flags.
- Run search, book details, table of contents, chapter content and discovery. The trace observes actual evaluations without rerunning scripts.
- Use full Chromium under Xvfb on demand. HTTP, redirects, script requests and browser resources share one admission budget.

For a coding agent, register the checkout’s `skills/legado-cli` directory in its skill search path or ask it to read [SKILL.md](skills/legado-cli/SKILL.md) directly. The workflow starts offline. Loading the skill does not grant permission for live requests.

## Install

Use Linux, Git, a POSIX shell, GNU `readlink` and **JDK 21**. Set `LEGADO_JDK` or `JAVA_HOME` to the installation directory; the former wins. Network enforcement relies on the JDK 21 SecurityManager. Deprecation warnings on stderr are expected. Do not substitute JDK 25. The wrapper pins Gradle 8.11.1 and Kotlin 2.3.10. The first build downloads Gradle and Maven dependencies. Use Gradle `--offline` once cached.

Run from the repository root. If the command already exists, check its origin before installing; do not overwrite another tool.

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

The symlink resolves the installation while relative arguments stay relative to your current directory. Rebuild with `./gradlew installDist` after code changes. Use `bin/legado-cli` or its symlink to load the rule probe and locate the browser bridge.

`git submodule update --init` checks out the pinned revision, not the latest branch tip. Maintainers must explicitly update, review licensing and replay differences, and commit the new gitlink. Do not edit or build inside `upstream/legado`.

## First replay

The [self-contained fixture](examples/probe.json) uses a `.invalid` domain and needs no network. The default probe follows the first book and first non-volume chapter. Discovery falls back to search rules when no discovery list is defined. `--skip-explore` stops after content without requesting discovery.

```sh
legado-cli replay examples/probe.json --pretty
legado-cli replay examples/probe.json --only-field ruleSearch.bookUrl
legado-cli replay examples/probe.json --break-at search.name
legado-cli replay examples/probe.json --skip-explore --max-requests 4
```

`--only-field` filters the trace, not execution. `--break-at stage.field` or `--break-at stepN` pauses after evaluation with a sanitized snapshot and remaining static fields in `data.breakpoint`. Both are offline only. A fixture contains `source`, `query` and `responses`. Keys are absolute URLs or `METHOD URL`. Values are text or objects with `status`, `headers` and `body`; use `base64` for binary content. A miss fails closed. `--fixture` also accepts a directory containing `probe.json`.

The examples below use `jq` to extract the synthetic source. Keep the temporary directory private and remove the session after use.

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

`validate` and `inspect` do not run scripts or access the network. Select one source with `--source-index 0`, `--source-url URL` or `--source-name NAME`; an array must resolve unambiguously for execution. `--explore-url URL` can replace the discovery index. Static checks cannot predict template values or every runtime branch.

## Optional WebView

Set `LEGADO_CHROMIUM` to the absolute path of `chrome` in a full Chrome/Chromium distribution. Install Python 3, Bubblewrap, Xvfb, xauth, fonts and Chromium runtime libraries. Linux must support unprivileged user namespaces. Running the launcher as root also requires system Python with `os.unshare` and permission for private mounts. The browser itself runs as a non-root user inside a mandatory outer sandbox. Do not disable isolation to work around setup failures.

```sh
printf '%s\n' '{"op":"health","mode":"offline"}' | webview-bridge/bin/legado-webview-bridge
```

Expect `ok: true`, `diagnostics.headless: false`, `admittedRequests: 0`. Offline loads allow only explicit loopback origins in `allowedOrigins`. Static responses do not turn into browser network services. Desktop Chromium is not Android WebView hardware. Browser caches do not persist between calls; media, interactive authentication and some native features are unavailable.

## Safety and diagnostics

- Use trusted rules only. The script engine, ClassShutter and network checks are not a sandbox for hostile code. Use `--live` only with explicit permission. `--allow-high-risk` relaxes the source entry gate only, never challenges or request limits.
- Defaults: `--min-interval-ms 1500` (minimum 500), `--max-requests 10`, `--max-redirects 5`, `--timeout-ms 15000`. Prefer at least 3000 ms and at most 5 requests for a small sample. Cross-process single-flight uses hashed host keys under `~/.local/state/legado-cli/locks`. Never use parallel runs or alternative sources to avoid limits. Stop at login walls, verification pages, CAPTCHAs, 403 or 429 responses. Never click, submit or bypass challenges.
- `--no-cookies` skips stored state and credentials, strips sensitive request headers, prevents cookie replay and refuses WebView loads. It conflicts with `--session-state` and `--cred-file`. It does not inspect arbitrary request bodies constructed by untrusted scripts.
- State is in memory by default. `--session-state FILE` stores private plaintext by mode and source, atomically replaced on success with mode **0600**. Keep it in a private directory. `--cred-file FILE` requires the same permissions and accepts string maps `headers` and `loginInfo`; `LEGADO_CLI_CRED_` environment variables are also supported. Keep real credentials out of source files, fixtures, arguments, logs and version control. Output filtering cannot prevent deliberate encoding by hostile scripts.
- Business commands write one JSON document to stdout. Use `--pretty` for indentation. Check `exitCode`, `diagnostics` and `budget`, then `stages[].requests` and `stages[].steps[]`. Exit codes: 0 success or breakpoint, 2 argument/selection, 3 validation, 4 policy/restriction, 5 rule/transport, 6 unsupported capability. See the [Agent Skill](skills/legado-cli/SKILL.md).

## Tests and license

```sh
./gradlew --console=plain origins test
python3 -B -m unittest -v tests.test_cli tests.test_webview
python3 -B webview-bridge/tests/offline.py
```

`origins` maps actual upstream compiler inputs to class files. Tests use a synthetic font, snapshots and loopback HTTP. The optional `python3 -B tests/diff.py "$SOURCES" "$TS_CLI" "$PR_SNAPSHOTS" "$OUT"` needs a separate 12-source input set, Bun baseline with dependencies installed, snapshots under `base/`, `head/`, `fx/` and a private output directory. None are required for installation.

Licensed under [GPL-3.0](LICENSE). Thanks to [Luoyacheng/legado](https://github.com/Luoyacheng/legado) and [Legado-E](https://github.com/Luoyacheng/legado-E). The `upstream/legado` gitlink pins `8b87c5aba4df91c39a3a0939a68a1180b9f2ee1c` and supplies Rhino, AnalyzeRule, AnalyzeUrl, WebBook, QueryTTF and CookieStore. Upstream notices remain in force, including GPL-2.0-only with the Classpath exception in some Rhino adapter files.
