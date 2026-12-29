package legado

import com.google.gson.JsonObject
import io.legado.app.data.appDb
import io.legado.app.data.entities.Book
import io.legado.app.data.entities.BookChapter
import io.legado.app.data.entities.BookSource
import io.legado.app.model.webBook.WebBook
import io.legado.app.utils.NetworkUtils
import legado.reader.*
import legado.reader.LibraryStore.TocEntry
import java.nio.file.Files
import java.nio.file.Path

internal class ReaderCommands(
    private val opts: Options, private val budget: Budget, private val data: Row,
    private val executed: MutableList<Row>, private val select: (List<Source>) -> List<Source>
) {
    private val store = LibraryStore(opts["home"]?.let(Path::of) ?: LibraryStore.defaultHome())
    private val account = opts["account"].orEmpty()
    private val fixture by lazy {
        opts["fixture"]?.let {
            val path = Path.of(it)
            parse(if (Files.isDirectory(path)) path.resolve("probe.json") else path).asJsonObject
        } ?: JsonObject()
    }
    private lateinit var src: Source
    private lateinit var source: BookSource
    private lateinit var book: LibraryStore.Book
    private val id get() = book.bookId
    private val online get() = opts.live || opts.has("fixture")
    private var restored = false

    private fun checkUrl(url: String) {
        if (url.substringAfter("://").substringBefore('/').contains('@') || Secrets.clean(url) != url)
            throw Stop("CREDENTIAL_IN_URL", 4)
    }
    private var chapters = emptyList<BookChapter>()

    private fun required(key: String) = opts[key] ?: throw Stop("INVALID_ARGUMENT", 2)

    private fun loadSource(saved: LibraryStore.Book? = null): Source {
        val path = opts.paths.singleOrNull() ?: saved?.sourcePath?.let(Path::of)
            ?: opts["fixture"]?.let(Path::of) ?: throw Stop("MISSING_SOURCE", 2)
        val input = if (Files.isDirectory(path)) fixture else parse(path)
        val raw = if (input.isJsonObject) input.asJsonObject["source"] ?: input else input
        val sources = expand(raw, path.toAbsolutePath().normalize().toString())
        src = select(sources.filter { saved == null || it.url == saved.sourceUrl }).single()
        if (src.name.isBlank() || src.url.isBlank()) throw Stop("INVALID_SOURCE", 3)
        checkUrl(src.url)
        return src
    }

    private fun open(profile: JsonObject? = null) {
        if (opts.live && !opts.has("allow-high-risk") && (src.login || src.risky)) throw Stop("HIGH_RISK", 4)
        source = src.entity()
        Session.open(opts, source, profile)
        Transport.setup(budget, fixture, src)
        Hooks.plan(listOf("info", "toc", "content"), src, opts)
    }

    private fun auth() {
        val age = opts["max-age-sec"]?.let { opts.number("max-age-sec", 0).toLong() }
        if (opts.action == "list") {
            data["profiles"] = store.listProfiles(age).filter { !opts.has("account") || it.account == account }
            return
        }
        val url = if (opts.paths.isEmpty() && !opts.has("fixture") && opts.has("source-url")) {
            required("source-url").also(::checkUrl)
        } else loadSource().url
        when (opts.action) {
            "status" -> data["profile"] = store.profileStatus(url, account, age)
            "logout" -> data["removed"] = store.deleteProfile(url, account)
            else -> {
                if (!::src.isInitialized) throw Stop("MISSING_SOURCE", 2)
                requireArg(opts.has("cred-file") || opts.interactiveBrowser, "LOGIN_INPUT_REQUIRED")
                val refresh = opts.action == "refresh"
                if (refresh && store.loadProfile(url, account) == null) throw Stop("PROFILE_MISSING", 5)
                var previous: JsonObject? = null
                if (refresh && opts.interactiveBrowser) store.withProfileState(url, account) { previous = it }
                open(previous)
                if (opts.interactiveBrowser) {
                    val target = src.raw.str("loginUrl").ifBlank { url }
                    val login = NetworkUtils.getAbsoluteURL(url, target)
                    budget.admit(login, "GET", false, false, browser = true, interactive = true).use {
                        Browser.interactive(login, "Login")
                        Guard.check()
                    }
                }
                val state = Session.profileState()
                if (!Session.hasCookies() && state.obj("profileHeaders").size() == 0 &&
                    state.obj("cache").keySet().none { it.startsWith("loginHeader_") }) throw Stop("NO_LOGIN_STATE", 5)
                data["profile"] = store.saveProfile(url, account, state)
            }
        }
    }

    private fun summary(b: LibraryStore.Book) = json.toJsonTree(b).asJsonObject.apply { remove("sourcePath") }

    suspend fun run() {
        opts.action?.let { data["action"] = it }
        when (opts.command) {
            "auth" -> return auth()
            "shelf" -> when (opts.action) {
                "list" -> {
                    data["books"] = store.listBooks().map(::summary)
                    return
                }
                "add" -> {
                    val s = loadSource()
                    val url = NetworkUtils.getAbsoluteURL(s.url, required("book-url"))
                    checkUrl(url)
                    book = store.upsertBook(LibraryStore.Book(s.url, url, opts["name"] ?: url,
                        opts["author"].orEmpty(), s.file, s.name))
                    data["bookId"] = id
                    data["book"] = summary(book)
                    return
                }
            }
        }
        book = store.getBook(required("book-id")) ?: throw Stop("BOOK_NOT_FOUND", 5)
        data["bookId"] = id
        when (opts.command) {
            "shelf" -> when (opts.action) {
                "show" -> data["book"] = summary(book)
                "remove" -> data["removed"] = store.removeBook(id)
                "progress" -> {
                    required("chapter")
                    progress(position(store.loadToc(id)), opts.number("offset", 0))
                }
            }
            "cache" -> {
                when (opts.action) {
                    "sync" -> sync()
                    "clear" -> data["cleared"] = store.clearCache(id)
                }
                data["cache"] = store.cacheStats(id)
                data["tocCount"] = store.loadToc(id).size
            }
            "read" -> read()
            "export" -> export()
        }
        if (restored) store.saveProfile(src.url, account, Session.profileState())
    }

    private suspend fun <T> stage(name: String, action: suspend () -> T): T {
        val stage = Stage(name, Hooks.group(name, src), src)
        executed += stage.record
        Hooks.current = stage
        try {
            val result = action()
            Guard.check()
            stage.failedField?.let { throw Stop("RULE_ERROR", 5) }
            Hooks.completed += name
            stage.record["ok"] = true
            return result
        } finally {
            stage.record["durationMs"] = elapsed(stage.started)
        }
    }

    private suspend fun refreshToc(): List<TocEntry> {
        loadSource(book)
        var profile: JsonObject? = null
        if (opts.live && !opts.anonymous && !opts.has("cred-file")) {
            val status = store.loadProfile(src.url, account)?.status
            if (status == "expired") throw Stop("PROFILE_EXPIRED", 4)
            if (opts.has("account") && status == null) throw Stop("PROFILE_MISSING", 5)
            restored = store.withProfileState(src.url, account) { profile = it }
        }
        open(profile)
        Session.book = Book(bookUrl = book.bookUrl, origin = src.url, originName = src.name, name = book.name)
        if (src.raw.has("ruleBookInfo") && !opts.has("toc-url")) {
            val info = stage("info") { WebBook.getBookInfoAwait(source, Session.book) }
            book = store.upsertBook(book.copy(name = info.name.ifBlank { book.name },
                author = info.author.ifBlank { book.author }, intro = info.intro.orEmpty(), kind = info.kind.orEmpty()))
        } else Session.book.tocUrl = opts["toc-url"]?.let { NetworkUtils.getAbsoluteURL(src.url, it) } ?: book.bookUrl
        chapters = stage("toc") {
            WebBook.getChapterListAwait(source, Session.book, runPerJs = true,
                isFromBookInfo = "info" in Hooks.completed).getOrThrow()
        }
        if (chapters.isEmpty()) throw Stop("EMPTY_TOC", 5)
        chapters.forEach(appDb.bookChapterDao::insert)
        val entries = chapters.mapIndexed { i, c ->
            TocEntry(i, Secrets.clean(c.title), Secrets.clean(c.getAbsoluteURL()), c.isVolume, c.isVip, c.isPay)
        }
        data["diff"] = store.saveToc(id, entries)
        return entries
    }

    private suspend fun body(entry: TocEntry, fetch: Boolean): LibraryStore.Chapter? {
        store.loadChapter(id, entry.index)?.takeIf { it.text.isNotBlank() }?.let { return it }
        if (!fetch) return null
        val chapter = chapters[entry.index]
        Session.chapter = chapter
        val text = stage("content") { WebBook.getContentAwait(source, Session.book, chapter, needSave = false) }
        if (text.isBlank()) throw Stop("EMPTY_CHAPTER", 5)
        return LibraryStore.Chapter(entry.index, entry.title, Secrets.clean(text), entry.url)
            .also { store.saveChapter(id, it) }
    }

    private fun range(total: Int) = try { parseChapterRange(opts["range"], total) }
        catch (_: IllegalArgumentException) { throw Stop("INVALID_RANGE", 2) }

    private suspend fun sync() {
        requireArg(online || opts.has("offline"), "LIVE_OPT_IN_REQUIRED")
        val toc = if (online) refreshToc() else store.loadToc(id)
        if (toc.isEmpty()) throw Stop("TOC_NOT_CACHED", 5)
        val selected = range(toc.size)
        data["missingChapters"] = toc.filter { !it.isVolume && it.index + 1 in selected && body(it, online) == null }
            .map { it.index + 1 }
    }

    private fun position(toc: List<TocEntry>): TocEntry {
        if (toc.isEmpty()) throw Stop("TOC_NOT_CACHED", 5)
        val previous = book.progress
        val current = previous?.let { p -> toc.firstOrNull { it.url == p.chapterUrl }?.index ?: p.chapterIndex }
            ?: toc.indexOfFirst { !it.isVolume }
        return when {
            opts.has("next") -> toc.firstOrNull { !it.isVolume && it.index > current }
            opts.has("prev") -> toc.lastOrNull { !it.isVolume && it.index < current }
            else -> toc.getOrNull(opts.number("chapter", current + 1, 1) - 1)?.takeUnless { it.isVolume }
        } ?: throw Stop("CHAPTER_OUT_OF_RANGE", 5)
    }

    private fun progress(entry: TocEntry, offset: Int) {
        data["chapterNumber"] = entry.index + 1
        data["progress"] = store.updateProgress(id, LibraryStore.Progress(entry.index, entry.url, entry.title, offset)).progress
    }

    private suspend fun read() {
        val toc = if (online) refreshToc() else store.loadToc(id)
        val entry = position(toc)
        val chapter = body(entry, chapters.isNotEmpty()) ?: throw Stop("CHAPTER_NOT_CACHED", 5)
        data["chapter"] = chapter
        val offset = book.progress?.takeIf { it.chapterUrl == entry.url }?.offset ?: 0
        progress(entry, opts.number("offset", offset))
    }

    private suspend fun export() {
        val format = try { ExportFormat.parse(required("format")) }
            catch (_: IllegalArgumentException) { throw Stop("INVALID_FORMAT", 2) }
        val output = Path.of(required("output"))
        val fetch = opts.has("fetch-missing")
        val toc = if (fetch) refreshToc() else store.loadToc(id)
        if (toc.isEmpty()) throw Stop("TOC_NOT_CACHED", 5)
        val selected = range(toc.size)
        val items = toc.map { e ->
            val text = if (!e.isVolume && e.index + 1 in selected) body(e, fetch)?.text.orEmpty() else ""
            ExportChapter(e.index + 1, e.title, e.url, e.isVolume, text)
        }
        val result = BookExporter.export(ExportBook(id, book.name, book.author, book.intro, book.sourceName,
            book.sourceUrl, book.kind), items, format, output, opts["range"])
        data.putAll(row("format" to opts["format"], "bytes" to result.bytes, "chapterCount" to result.chapterCount,
            "volumeCount" to result.volumeCount, "missingChapters" to result.missingChapters))
    }
}
