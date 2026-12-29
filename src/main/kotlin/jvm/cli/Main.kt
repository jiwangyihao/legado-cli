package legado

import com.google.gson.*
import com.script.rhino.RhinoScriptEngine
import io.legado.app.data.appDb
import io.legado.app.data.entities.*
import io.legado.app.help.source.exploreKinds
import io.legado.app.model.webBook.WebBook
import io.legado.app.utils.NetworkUtils
import kotlinx.coroutines.runBlocking
import java.nio.file.Files
import java.nio.file.Path
import kotlin.system.exitProcess

fun bookData(b: Book) = row("bookUrl" to b.bookUrl,"tocUrl" to b.tocUrl,"name" to b.name,"author" to b.author,
    "kind" to b.kind,"coverUrl" to b.coverUrl,"intro" to b.intro,"lastChapter" to b.latestChapterTitle,"wordCount" to b.wordCount)
fun chapterData(c: BookChapter) = row("title" to c.title,"chapterName" to c.title,"url" to c.getAbsoluteURL(),
    "chapterUrl" to c.getAbsoluteURL(),"isVolume" to c.isVolume,"isVip" to c.isVip,"isPay" to c.isPay,"index" to c.index)

internal suspend fun BookSource.exploreUrlAt(index: Int): String? {
    // Upstream's suspend runScriptWithContext enters Rhino before evalJS initializes its factory.
    RhinoScriptEngine
    var remaining = index
    for (kind in exploreKinds()) {
        val url = kind.url
        if (url.isNullOrBlank() || kind.title.startsWith("ERROR:")) continue
        if (remaining-- == 0) return url
    }
    return null
}

private class Run(val argv: Array<String>) {
    private val diagnostics = mutableListOf<Row>()
    private val unsupported = mutableListOf<String>()
    private val executed = mutableListOf<Row>()
    private val data = row()
    private val report = row("schemaVersion" to "0.1.0","command" to (argv.firstOrNull()?.takeIf { it in commands } ?: "unknown"),
        "engineBaseline" to "Luoyacheng/legado","mode" to "offline","source" to null,"data" to data,"diagnostics" to diagnostics,
        "budget" to row("maxRequests" to 10,"usedRequests" to 0,"redirectHops" to 0,"jsNetworkCalls" to 0,"minIntervalMs" to 1500),
        "stages" to executed,"capabilities" to row("unsupported" to unsupported))
    private lateinit var opts: Options
    private lateinit var src: Source
    private lateinit var source: BookSource
    private var fixture = JsonObject()
    private fun select(list: List<Source>): List<Source> {
        val matches = when {
            opts.has("source-index") -> list.filter { it.index == opts.number("source-index",0) }
            opts.has("source-name") -> list.filter { it.name.contains(opts["source-name"]!!,true) }
            opts.has("source-url") -> opts["source-url"]!!.let { value -> list.filter { it.url == value }.ifEmpty { list.filter { it.url.contains(value) } } }
            opts.static -> return list
            else -> list
        }
        if (matches.size != 1) {
            data["candidates"] = list.map { it.id }
            throw Stop("SOURCE_SELECTION",2)
        }
        report["source"] = matches.single().id
        return matches
    }
    private fun static() {
        val files = opts.paths.flatMap { path ->
            if (Files.isDirectory(path)) Files.walk(path).use { paths ->
                paths.filter { Files.isRegularFile(it) && it.toString().endsWith(".json",true) && it.none { part -> part.toString() == "utils" } }.sorted().toList()
            } else listOf(path)
        }
        val all = files.flatMap { p ->
            try { expand(parse(p),p.toString()) } catch (e: Stop) { listOf(Source(JsonObject(),0,p.toString())) }
        }
        val profiles = select(all).map { it.profile() }
        val valid = profiles.count { it["valid"] == true }
        data.putAll(row("files" to files.size,"total" to profiles.size,"valid" to valid,"invalid" to profiles.size-valid,"sources" to profiles))
        if (profiles.isEmpty() || valid != profiles.size) throw Stop("VALIDATION_FAILED",3)
    }
    private fun absolute(name: String, default: String) = opts[name]?.let { NetworkUtils.getAbsoluteURL(src.url,it) } ?: default
    private suspend fun execute(name: String): Any {
        val book = Session.book
        return when (name) {
            "search" -> {
                val query = opts["query"] ?: fixture.str("query")
                requireArg(query.isNotBlank())
                val results = WebBook.searchBookAwait(source,query)
                if (results.isEmpty()) throw Stop("NO_BOOK",5)
                Session.book = results.first().toBook()
                results.map { bookData(it.toBook()) }
            }
            "info" -> {
                val url = absolute("book-url",book.bookUrl)
                if (book.bookUrl != url) Session.book = Book(bookUrl=url,origin=src.url,originName=src.name)
                bookData(WebBook.getBookInfoAwait(source,Session.book))
            }
            "toc" -> {
                if (book.bookUrl.isBlank()) book.bookUrl = src.url
                book.tocUrl = absolute("toc-url",book.tocUrl)
                val chapters = WebBook.getChapterListAwait(source,book,runPerJs=true,isFromBookInfo="info" in Hooks.completed).getOrThrow()
                chapters.forEach(appDb.bookChapterDao::insert)
                Session.chapter = chapters.firstOrNull { !it.isVolume } ?: chapters.first()
                row("pages" to pages(),"chapters" to chapters.map(::chapterData))
            }
            "content" -> {
                if (book.bookUrl.isEmpty()) book.bookUrl = src.url
                if (book.tocUrl.isEmpty()) book.tocUrl = book.bookUrl
                opts["chapter-url"]?.let {
                    if (Session.chapter.getAbsoluteURL() != absolute("chapter-url",it)) Session.chapter = BookChapter(url=it,baseUrl=book.tocUrl,bookUrl=book.bookUrl)
                }
                val content = WebBook.getContentAwait(source,book,Session.chapter,needSave=false)
                row("title" to Session.chapter.title,"text" to content,"pages" to pages())
            }
            "explore" -> {
                val url = opts["explore-url"] ?: source.exploreUrlAt(opts.number("explore-index",0))
                    ?: throw Stop("EXPLORE_SELECTION",2)
                WebBook.exploreBookAwait(source,url).map { bookData(it.toBook()) }
            }
            else -> throw Stop("INVALID_ARGUMENT",2)
        }
    }
    private fun pages() = Hooks.current!!.requests.count { it["js"] == false && it["redirect"] == false }.coerceAtLeast(1)
    private suspend fun dynamic(budget: Budget) {
        val path = opts.paths.first()
        val replay = opts.command == "replay"
        val f = if (replay) path else opts["fixture"]?.let(Path::of)
        if (f != null) fixture = parse(if (Files.isDirectory(f)) f.resolve("probe.json") else f).asJsonObject
        val input = if (replay) fixture["source"] ?: throw Stop("MISSING_SOURCE",2) else parse(path)
        src = select(expand(input,path.toString())).single()
        if (src.name.isBlank() || src.url.isBlank()) throw Stop("INVALID_SOURCE",3)
        if (opts.live && !opts.has("allow-high-risk") && (src.login || src.risky)) throw Stop("HIGH_RISK",4)
        source = src.entity()
        Session.open(opts,source)
        Transport.setup(budget,fixture,src)
        val names = if (replay || opts.command == "run") stages.keys.filter {
            it != "explore" || (!opts.has("skip-explore") && (!source.exploreUrl.isNullOrBlank() || opts.has("explore-url")))
        } else listOf(opts.command)
        Hooks.plan(names,src,opts)
        for (name in names) {
            val stage = Stage(name,Hooks.group(name,src),src)
            executed += stage.record
            Hooks.current = stage
            try {
                val result = execute(name)
                Guard.check()
                stage.failedField?.let {
                    stage.field = it
                    throw Stop("RULE_ERROR",5)
                }
                data[name] = result
                Hooks.completed += name
                stage.record["ok"] = true
            } finally {
                stage.record["durationMs"] = elapsed(stage.started)
            }
        }
        if (opts.has("break-at")) throw Stop("BREAKPOINT_NOT_REACHED",2)
        if (opts.has("only-field") && executed.all { (it["steps"] as List<*>).isEmpty() }) throw Stop("FIELD_NOT_FOUND",2)
        Session.save()
    }
    private fun remoteDebug() {
        val path = opts.paths.first()
        src = select(expand(parse(path), path.toString())).single()
        if (src.name.isBlank() || src.url.isBlank()) throw Stop("INVALID_SOURCE", 3)
        RemoteWeb.debug(opts, src, data, executed)
    }
    fun run(stdout: java.io.PrintStream): Int {
        var exit = 0
        try {
            opts = Options(argv)
            report["mode"] = opts.mode
            val budget = Budget(opts)
            report["budget"] = budget.counts
            when {
                opts.reader -> runBlocking { ReaderCommands(opts, budget, data, executed, ::select).run() }
                opts.static -> static()
                opts.remoteDebug -> remoteDebug()
                else -> runBlocking { dynamic(budget) }
            }
        } catch (t: Throwable) {
            val stage = Hooks.current
            val stop = Guard.failure ?: t as? Stop ?: when (t) {
                is NoSuchFileException -> Stop("FILE_NOT_FOUND",2)
                is JsonParseException -> Stop("INVALID_JSON",3)
                else -> Stop("STAGE_FAILED",5)
            }
            exit = stop.exit
            if (exit == 0) {
                stage?.record?.putAll(row("ok" to true,"paused" to true))
                data["breakpoint"] = Hooks.breakpoint
            } else {
                stage?.record?.set("ok",false)
                val detail = row("code" to stop.code,"message" to (if (stop.code == "STAGE_FAILED") t.javaClass.simpleName else stop.code),
                    "stage" to stage?.name,"rule" to stage?.field)
                stop.capability?.let {
                    unsupported += it
                    detail.putAll(row("capability" to it,"remediation" to "Use the Android runtime for this capability"))
                }
                diagnostics += detail
            }
        }
        report["exitCode"] = exit
        report["ok"] = exit == 0
        val output = Secrets.sanitize(json.toJsonTree(report))
        stdout.println(if ("--pretty" in argv) json.newBuilder().setPrettyPrinting().create().toJson(output) else json.toJson(output))
        return exit
    }
}
fun main(args: Array<String>) {
    when (args.singleOrNull()) {
        "--version" -> return println("legado-cli ${Run::class.java.`package`.implementationVersion}")
        "--help", "-h" -> return println("""
            legado-cli <command> <source.json> [options]
              validate <paths...> | inspect <path>   Check local sources without running scripts
              replay <probe.json>                    Run an offline fixture
              search --query TEXT | info --book-url URL | toc --toc-url URL
              content --chapter-url URL | explore [--explore-index N | --explore-url URL]
              run --query TEXT [--skip-explore]      First book and chapter, then discovery unless skipped
              remote-debug --legado-web URL --query TEXT [--ws-port N] [--timeout-ms N] [--keep-saved]
            Reader: auth login|refresh|status|list|logout [SOURCE] [--account LABEL]
              shelf add SOURCE --book-url URL | shelf list|show|remove|progress
              cache sync|status|clear | read [--chapter N|--next|--prev]
              export --format txt|md|epub --output FILE [--range SPEC] [--fetch-missing]
              --book-id ID --home DIR [--offline | --fixture FILE | --live]
            Select one: --source-index N | --source-url URL | --source-name NAME
            Execution: --fixture FILE_OR_DIR | --live (explicit permission required)
            Replay: --only-field GROUP.FIELD | --break-at STAGE.FIELD|stepN
            Limits: --min-interval-ms 1500 (min 500) --max-requests 10 --max-redirects 5 --timeout-ms 15000
            Privacy: --no-cookies (no credentials, session or WebView loads) | --session-state FILE --cred-file FILE
            Interactive: --interactive-browser (live GETs open directly in a visible browser; requires a desktop for manual verification)
            Output: --json (default) | --pretty. Stop on challenges, login walls or rate limits.
        """.trimIndent())
    }
    val out = System.out
    System.setOut(java.io.PrintStream(java.io.OutputStream.nullOutputStream()))
    val runner = Run(args)
    exitProcess(runner.run(out))
}
