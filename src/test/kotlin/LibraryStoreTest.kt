package legado.reader

import com.google.gson.JsonParser
import legado.*
import legado.reader.LibraryStore.*
import org.junit.jupiter.api.Assertions.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import org.junit.jupiter.api.condition.EnabledOnOs
import org.junit.jupiter.api.condition.OS
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.attribute.PosixFilePermissions
import java.time.Clock
import java.time.Instant
import java.time.ZoneOffset

class LibraryStoreTest {
    @TempDir lateinit var tmp: Path
    private val home get() = tmp.resolve("private/home")
    private fun store(seconds: Long = 1000) = LibraryStore(home, Clock.fixed(Instant.ofEpochSecond(seconds), ZoneOffset.UTC))
    private val book = Book("source", "url", "书名", sourcePath = "source.json", sourceName = "站点")
    private val id = book.bookId
    private val toc = listOf(TocEntry(0, "卷", "v", true), TocEntry(1, "一", "a"), TocEntry(2, "二", "b"))
    private fun session(secret: String) = JsonParser.parseString("""{
        "cookies":{"a":{"value":"$secret","expires":9000.5},"b":{"expires":-1},"c":{"expires":11000}},
        "jar":{"domain":"sid=$secret"},"cache":{"token":"$secret"},"userAgent":"ua","password":"discard"
    }""").asJsonObject

    @Test fun profilesAreIsolatedAndOnlyExposeMetadata() {
        val s = store()
        val p = s.saveProfile("source", "a", session("private-one"))
        s.saveProfile("source", "b", session("private-two"))
        s.saveProfile("other", "a", session("private-three"))
        assertEquals(3, store().listProfiles().size)
        assertEquals(p, store().loadProfile("source", "a"))
        val report = json.toJson(listOf(p, s.listProfiles(), s.profileStatus("source", "a")))
        assertFalse(report.contains("private-"))
        assertTrue(store().withProfileState("source", "a") {
            assertEquals("sid=private-one", it["jar"].asJsonObject["domain"].asString)
            assertEquals("ua", it["userAgent"].asString)
            assertFalse(it.has("password"))
        })
        assertTrue(s.deleteProfile("source", "a"))
        assertFalse(s.deleteProfile("source", "a"))
        assertNull(s.loadProfile("source", "a"))
        assertEquals("missing", s.profileStatus("source", "a").status)
        assertEquals(2, s.listProfiles().size)
    }

    @Test fun deadlinesUseEarliestPersistentCookieOrMaxAge() {
        val p = store().saveProfile("s", state = session("test"))
        assertEquals(9000500L, p.earliestCookieExpiry)
        assertEquals("active", p.status)
        assertEquals("expiring_soon", store(9000).profileStatus("s").status)
        assertEquals("expired", store(9001).profileStatus("s").status)
        assertEquals(9001000L, store().loadProfile("s")?.lastCheckedAt)
        assertEquals("expired", store(1060).profileStatus("s", maxAgeSec = 60).status)
        val empty = session("test").apply { remove("cookies") }
        store().saveProfile("s", state = empty)
        assertEquals("active", store(100000).profileStatus("s").status)
    }

    @Test fun shelfRedactsCredentialsAndRetainsProgressOnRefresh() {
        val s = store()
        assertEquals("source|url".sha256().take(16), id)
        s.upsertBook(book.copy(intro = "Authorization: Bearer private-key", author = "password=private-key"))
        val progress = Progress(2, "b?token=private-key", "标题", 37)
        val saved = s.updateProgress(id, progress)
        assertFalse(Files.readString(home.resolve("library.json")).contains("private-key"))
        assertFalse(json.toJson(saved).contains("private-key"))
        store().upsertBook(book.copy(name = "更名"))
        assertEquals(saved.progress, s.getBook(id)?.progress)
        assertEquals(37, saved.progress?.offset)
        assertEquals(1000000L, saved.progress?.updatedAt)
        assertEquals("更名", s.listBooks().single().name)
        assertThrows(IllegalArgumentException::class.java) { s.updateProgress(id, Progress(-1)) }
        assertTrue(s.removeBook(id))
        assertFalse(s.removeBook(id))
        assertNull(s.getBook(id))
    }

    @Test fun diffInvalidatesOnlyRemovedAndChangedBodies() {
        val s = store()
        s.upsertBook(book)
        assertEquals(listOf(0, 1, 2), s.saveToc(id, toc).added)
        toc.forEach { s.saveChapter(id, Chapter(it.index, it.title, "正文")) }
        val next = listOf(toc[0], toc[1].copy(title = "改"), TocEntry(3, "三", "c"))
        val diff = TocDiff(listOf(3), listOf(2), listOf(1), listOf(0))
        assertEquals(diff, store().diffToc(id, next))
        assertEquals(toc, s.loadToc(id))
        assertEquals(diff, s.saveToc(id, next))
        assertEquals(next, store().loadToc(id))
        assertEquals(3, s.getBook(id)?.tocCount)
        assertEquals(listOf(0), s.listCachedIndices(id))
        assertThrows(IllegalArgumentException::class.java) { s.saveToc(id, next + next.first()) }
        assertTrue(s.removeBook(id))
        assertTrue(s.loadToc(id).isEmpty())
        assertNull(s.loadChapter(id, 0))
    }

    @Test fun cacheCountsBytesAndClearsOnlyBodies() {
        val s = store()
        s.upsertBook(book)
        s.saveToc(id, toc)
        val c = Chapter(1, "一", "段落\n正文", "a")
        assertNull(s.loadChapter(id, 1))
        s.saveChapter(id, c)
        assertEquals(c, store().loadChapter(id, 1))
        assertEquals(CacheStats(1, Files.size(home.resolve("books/$id/chapters/1.json"))), s.cacheStats(id))
        assertEquals(1, s.clearCache(id))
        assertEquals(0, s.clearCache(id))
        assertEquals(toc, s.loadToc(id))
        assertEquals(CacheStats(0, 0), s.cacheStats(id))
        assertThrows(IllegalArgumentException::class.java) { s.loadChapter("../outside", 0) }
    }

    @Test @EnabledOnOs(OS.LINUX, OS.MAC)
    fun privateModesAtomicReplacementAndUnsafePermissions() {
        val s = store()
        s.saveProfile("s", state = session("test"))
        s.upsertBook(book)
        s.saveToc(id, toc)
        s.saveChapter(id, Chapter(1, "title", "text"))
        val file = home.resolve("library.json")
        val original = Files.readString(file)
        val link = Files.createLink(tmp.resolve("snapshot"), file)
        s.upsertBook(book.copy(name = "changed"))
        assertEquals(original, Files.readString(link))
        assertNotEquals(original, Files.readString(file))
        Files.walk(home).use { paths -> paths.forEach {
            assertFalse(it.toString().endsWith(".tmp"))
            assertEquals(if (Files.isDirectory(it)) privateDirMode else privateMode, Files.getPosixFilePermissions(it))
        } }
        Files.setPosixFilePermissions(file, PosixFilePermissions.fromString("rw-r--r--"))
        assertThrows(Stop::class.java) { s.listBooks() }
        Files.setPosixFilePermissions(home, PosixFilePermissions.fromString("rwxr-xr-x"))
        assertThrows(IllegalArgumentException::class.java) { s.listProfiles() }
    }

    @Test @EnabledOnOs(OS.LINUX, OS.MAC)
    fun rejectsAncestorDirectoryAndFileSymlinks() {
        val s = store()
        s.upsertBook(book)
        val outside = Files.createDirectory(tmp.resolve("outside"))
        Files.createSymbolicLink(home.resolve("profiles"), outside)
        assertThrows(IllegalArgumentException::class.java) { s.saveProfile("s", state = session("x")) }
        val alias = Files.createSymbolicLink(tmp.resolve("alias"), outside)
        assertThrows(IllegalArgumentException::class.java) { LibraryStore(alias.resolve("nested")).listBooks() }
        assertFalse(Files.exists(outside.resolve("nested")))
        s.saveToc(id, toc)
        val target = Files.writeString(outside.resolve("file"), "safe")
        Files.createSymbolicLink(home.resolve("books/$id/chapters/1.json"), target)
        assertThrows(Stop::class.java) { s.loadChapter(id, 1) }
        assertThrows(Stop::class.java) { s.saveChapter(id, Chapter(1, "a", "b")) }
        assertThrows(Stop::class.java) { s.clearCache(id) }
        assertEquals("safe", Files.readString(target))
    }
}
