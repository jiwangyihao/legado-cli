package legado.reader

import com.google.gson.JsonObject
import legado.*
import java.nio.file.*
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.StandardCopyOption.*
import java.nio.file.attribute.PosixFilePermissions
import java.time.Clock

/** All timestamps are epoch milliseconds. Session cookie expires is supplied in seconds. */
class LibraryStore(val home: Path = defaultHome(), private val clock: Clock = Clock.systemUTC()) {
    companion object {
        fun defaultHome(): Path = System.getenv("LEGADO_CLI_HOME")?.takeIf { it.isNotBlank() }
            ?.let { Path.of(it) } ?: Path.of(System.getProperty("user.home"), ".local/share/legado-cli")

        fun bookId(sourceUrl: String, bookUrl: String) = "$sourceUrl|$bookUrl".sha256().take(16)
        fun profileId(sourceUrl: String, account: String = "") =
            "${sourceUrl.length}:$sourceUrl$account".sha256()

        private val monitor = Any()
        private val chapterFile = Regex("(0|[1-9][0-9]*)[.]json")
    }

    data class Profile(val profileId: String, val sourceUrl: String, val account: String,
                       val savedAt: Long?, val earliestCookieExpiry: Long?, val lastCheckedAt: Long?,
                       val status: String)
    data class Progress(val chapterIndex: Int, val chapterUrl: String = "", val chapterTitle: String = "",
                        val offset: Int = 0, val updatedAt: Long = 0)
    data class Book(val sourceUrl: String, val bookUrl: String, val name: String, val author: String = "",
                    val sourcePath: String = "", val sourceName: String = "", val intro: String = "",
                    val kind: String = "", val coverUrl: String = "", val progress: Progress? = null,
                    val tocCount: Int = 0, val tocUpdatedAt: Long? = null,
                    val bookId: String = bookId(sourceUrl, bookUrl))
    data class TocEntry(val index: Int, val title: String, val url: String, val isVolume: Boolean = false,
                        val isVip: Boolean = false, val isPay: Boolean = false)
    data class TocDiff(val added: List<Int>, val removed: List<Int>, val updated: List<Int>,
                       val unchanged: List<Int>)
    data class Chapter(val index: Int, val title: String, val text: String, val url: String = "")
    data class CacheStats(val count: Int, val bytes: Long)

    private val root = home.toAbsolutePath().normalize()
    private val library = root.resolve("library.json")
    private fun now() = clock.millis()

    private fun directory(path: Path): Path {
        // Check existing ancestors before creating anything, including a missing home.
        for (p in generateSequence(path) { it.parent }.toList().asReversed()) {
            require(!Files.isSymbolicLink(p)) { "Symlink not allowed" }
            if (Files.notExists(p, NOFOLLOW_LINKS)) createPrivateDir(p)
            require(Files.isDirectory(p, NOFOLLOW_LINKS))
            if (p.startsWith(root) && isPosixFs(p)) {
                require(Files.getPosixFilePermissions(p, NOFOLLOW_LINKS) == PosixFilePermissions.fromString("rwx------") &&
                    Files.getOwner(p, NOFOLLOW_LINKS).name == System.getProperty("user.name")) { "Private directory required" }
            }
        }
        return path
    }

    private fun exists(path: Path): Boolean {
        if (Files.notExists(path, NOFOLLOW_LINKS)) return false
        privateFile(path)
        return true
    }

    // Serialize read-modify-write across CLI processes as well as store instances.
    private fun <T> locked(action: () -> T): T = synchronized(monitor) {
        val path = directory(root).resolve(".lock")
        exists(path)
        openPrivateChannel(path).use { ch -> ch.lock().use { action() } }
    }

    private inline fun <reified T> read(path: Path): T? {
        if (!exists(path)) return null
        return Files.newInputStream(path, NOFOLLOW_LINKS).bufferedReader().use {
            try { requireNotNull(json.fromJson(it, T::class.java)) }
            catch (_: RuntimeException) { throw IllegalArgumentException("Invalid private store data") }
        }
    }

    private fun write(path: Path, value: Any) {
        exists(path)
        val tmp = createPrivateTempFile(path.parent, ".store-", ".tmp")
        try {
            Files.newBufferedWriter(tmp, Charsets.UTF_8, StandardOpenOption.WRITE, NOFOLLOW_LINKS).use { json.toJson(value, it) }
            try { Files.move(tmp, path, ATOMIC_MOVE, REPLACE_EXISTING) }
            catch (_: AtomicMoveNotSupportedException) { Files.move(tmp, path, REPLACE_EXISTING) }
        } finally { Files.deleteIfExists(tmp) }
    }

    private fun delete(path: Path) = exists(path) && Files.deleteIfExists(path)
    private fun profiles() = directory(root.resolve("profiles"))
    private fun profilePath(sourceUrl: String, account: String) =
        profiles().resolve(profileId(sourceUrl, account) + ".json")

    private fun summary(path: Path, state: JsonObject, maxAgeSec: Long?, check: Boolean = false): Profile {
        val saved = state["savedAt"].asLong
        val expiry = state["earliestCookieExpiry"]?.takeUnless { it.isJsonNull }?.asLong
        val deadline = maxAgeSec?.let {
            require(it >= 0)
            minOf(expiry ?: Long.MAX_VALUE, Math.addExact(saved, Math.multiplyExact(it, 1000L)))
        } ?: expiry
        val time = now()
        val status = when {
            deadline == null -> "active"
            deadline <= time -> "expired"
            deadline - time <= 3600000 -> "expiring_soon"
            else -> "active"
        }
        if (check) {
            state.addProperty("lastCheckedAt", time)
            write(path, state)
        }
        return Profile(path.fileName.toString().removeSuffix(".json"), Secrets.clean(state["sourceUrl"].asString),
            Secrets.clean(state["account"].asString), saved, expiry, state["lastCheckedAt"].asLong, status)
    }

    fun saveProfile(sourceUrl: String, account: String = "", state: JsonObject): Profile = locked {
        val path = profilePath(sourceUrl, account)
        val data = JsonObject()
        for (key in listOf("jar", "cookies", "userAgent", "cache", "profileHeaders")) state[key]?.let { data.add(key, it.deepCopy()) }
        val cookies = data["cookies"]
        val entries = when {
            cookies == null -> emptyList()
            cookies.isJsonArray -> cookies.asJsonArray.toList()
            else -> cookies.asJsonObject.entrySet().map { it.value }
        }
        val expiry = entries.mapNotNull { it.asJsonObject["expires"]?.takeUnless { e -> e.isJsonNull }?.asDouble }
            .filter { it >= 0 }.minOrNull()?.let { (it * 1000).toLong() }
        data.addProperty("earliestCookieExpiry", expiry)
        data.addProperty("sourceUrl", Secrets.clean(sourceUrl))
        data.addProperty("account", Secrets.clean(account))
        data.addProperty("savedAt", now())
        data.addProperty("lastCheckedAt", now())
        write(path, data)
        summary(path, data, null)
    }

    fun loadProfile(sourceUrl: String, account: String = "", maxAgeSec: Long? = null): Profile? = locked {
        val path = profilePath(sourceUrl, account)
        read<JsonObject>(path)?.let { summary(path, it, maxAgeSec) }
    }

    /** Trusted Session adapter only. Never serialize the callback argument to a report. */
    internal fun withProfileState(sourceUrl: String, account: String = "", restore: (JsonObject) -> Unit): Boolean {
        val state = locked { read<JsonObject>(profilePath(sourceUrl, account)) } ?: return false
        restore(state)
        return true
    }

    fun profileStatus(sourceUrl: String, account: String = "", maxAgeSec: Long? = null): Profile = locked {
        val path = profilePath(sourceUrl, account)
        read<JsonObject>(path)?.let { summary(path, it, maxAgeSec, check = true) }
            ?: Profile(profileId(sourceUrl, account), Secrets.clean(sourceUrl), Secrets.clean(account), null, null, null, "missing")
    }

    fun listProfiles(maxAgeSec: Long? = null): List<Profile> = locked {
        Files.newDirectoryStream(profiles(), "*.json").use { paths ->
            paths.sorted().map { summary(it, requireNotNull(read<JsonObject>(it)), maxAgeSec) }
        }
    }

    fun deleteProfile(sourceUrl: String, account: String = "") = locked { delete(profilePath(sourceUrl, account)) }

    private fun shelf() = read<JsonObject>(library) ?: JsonObject()
    private fun lookup(books: JsonObject, id: String): Book? = books[id]?.let { json.fromJson(it, Book::class.java) }
    private fun put(books: JsonObject, book: Book): Book {
        books.add(book.bookId, json.toJsonTree(book))
        write(library, books)
        return book
    }

    fun upsertBook(book: Book): Book = locked {
        val books = shelf()
        val id = bookId(book.sourceUrl, book.bookUrl)
        val old = lookup(books, id)
        val clean = json.fromJson(Secrets.sanitize(json.toJsonTree(book)), Book::class.java)
        put(books, clean.copy(bookId = id, progress = old?.progress ?: clean.progress,
            tocCount = old?.tocCount ?: 0, tocUpdatedAt = old?.tocUpdatedAt))
    }

    fun getBook(bookId: String): Book? = locked { lookup(shelf(), bookId) }
    fun listBooks(): List<Book> = locked { shelf().entrySet().map { json.fromJson(it.value, Book::class.java) } }
    fun removeBook(bookId: String): Boolean = locked {
        val books = shelf()
        if (books.remove(bookId) == null) return@locked false
        val dir = chapters(bookId)
        indices(dir).forEach { delete(dir.resolve("$it.json")) }
        delete(toc(bookId))
        write(library, books)
        true
    }

    fun updateProgress(bookId: String, progress: Progress): Book = locked {
        require(progress.chapterIndex >= 0 && progress.offset >= 0)
        val books = shelf()
        val book = requireNotNull(lookup(books, bookId))
        put(books, book.copy(progress = progress.copy(chapterUrl = Secrets.clean(progress.chapterUrl),
            chapterTitle = Secrets.clean(progress.chapterTitle), updatedAt = now())))
    }

    private fun bookDir(id: String): Path {
        require(id.matches(Regex("[0-9a-f]{16}")))
        return directory(root.resolve("books").resolve(id))
    }
    private fun toc(id: String) = bookDir(id).resolve("toc.json")
    private fun chapters(id: String) = directory(bookDir(id).resolve("chapters"))
    private fun previous(id: String) = read<Array<TocEntry>>(toc(id))?.toList().orEmpty()
    fun loadToc(bookId: String): List<TocEntry> = locked { previous(bookId) }

    private fun compare(old: List<TocEntry>, entries: List<TocEntry>): TocDiff {
        val before = old.associateBy { it.index }
        val after = entries.associateBy { it.index }
        require(after.size == entries.size && after.keys.all { it >= 0 })
        val common = before.keys intersect after.keys
        val (same, changed) = common.partition { before[it] == after[it] }
        return TocDiff((after.keys - before.keys).sorted(), (before.keys - after.keys).sorted(),
            changed.sorted(), same.sorted())
    }

    fun diffToc(bookId: String, entries: List<TocEntry>): TocDiff = locked { compare(previous(bookId), entries) }
    fun saveToc(bookId: String, entries: List<TocEntry>): TocDiff = locked {
        val books = shelf()
        val book = requireNotNull(lookup(books, bookId))
        val diff = compare(previous(bookId), entries)
        val dir = chapters(bookId)
        for (i in diff.removed + diff.updated) delete(dir.resolve("$i.json"))
        write(toc(bookId), entries)
        put(books, book.copy(tocCount = entries.size, tocUpdatedAt = now()))
        diff
    }

    fun saveChapter(bookId: String, chapter: Chapter) = locked {
        require(chapter.index >= 0)
        write(chapters(bookId).resolve("${chapter.index}.json"), chapter)
    }
    fun loadChapter(bookId: String, index: Int): Chapter? = locked {
        require(index >= 0)
        read<Chapter>(chapters(bookId).resolve("$index.json"))
    }

    private fun indices(dir: Path): List<Int> = Files.newDirectoryStream(dir).use { paths ->
        paths.mapNotNull { path ->
            val name = path.fileName.toString()
            if (chapterFile.matches(name) && exists(path)) name.removeSuffix(".json").toInt() else null
        }.sorted()
    }

    fun listCachedIndices(bookId: String): List<Int> = locked { indices(chapters(bookId)) }
    fun cacheStats(bookId: String): CacheStats = locked {
        val dir = chapters(bookId)
        val cached = indices(dir)
        CacheStats(cached.size, cached.sumOf { Files.size(dir.resolve("$it.json")) })
    }

    /** Clears chapter bodies only; offline TOC and progress survive. */
    fun clearCache(bookId: String): Int = locked {
        val dir = chapters(bookId)
        indices(dir).count { delete(dir.resolve("$it.json")) }
    }
}
