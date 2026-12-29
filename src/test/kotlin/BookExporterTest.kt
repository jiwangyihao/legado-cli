package legado.reader

import org.junit.jupiter.api.Assertions.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.attribute.PosixFilePermissions
import java.util.zip.CRC32
import java.util.zip.ZipEntry
import java.util.zip.ZipInputStream
import javax.xml.parsers.DocumentBuilderFactory

class BookExporterTest {
    @TempDir lateinit var dir: Path
    private val special = "<&>\"'😀"
    private val book = ExportBook(special, "书*名", "作者$special", "简介$special", sourceUrl = "private-url")
    private val chapters = listOf(
        ExportChapter(0, "卷#一", isVolume = true),
        ExportChapter(1, "章[一]$special", text = "段落$special\r\n# link(x)\u0001"),
        ExportChapter(2, "空章", text = "  \n"),
        ExportChapter(3, "末章", text = "末段")
    )

    @Test fun formats() {
        assertEquals(ExportFormat.TXT, ExportFormat.parse("txt"))
        assertEquals(ExportFormat.MARKDOWN, ExportFormat.parse("md"))
        assertEquals(ExportFormat.MARKDOWN, ExportFormat.parse("markdown"))
        assertEquals(ExportFormat.EPUB, ExportFormat.parse("EPUB"))
        assertThrows(IllegalArgumentException::class.java) { ExportFormat.parse("html") }
    }

    @Test fun ranges() {
        for (spec in listOf(null, "all", "1-10", "1-", "-10")) {
            assertEquals(1..10, BookExporter.parseChapterRange(spec, 10))
        }
        assertEquals(5..5, parseChapterRange("5", 10))
        assertEquals(5..10, parseChapterRange("5-", 10))
        assertEquals(1..5, parseChapterRange("-5", 10))
        assertEquals(2..4, parseChapterRange("2-4", 10))
        assertTrue(parseChapterRange(null, 0).isEmpty())
        assertThrows(IllegalArgumentException::class.java) { parseChapterRange(null, -1) }
        for (bad in listOf("", "-", "0", "11", "2-1", "-0", "-11", "0-1", "11-", "1-11",
            "1--2", "1-2-3", "1,2", "x", " 1", "+1", "2147483648")) {
            assertThrows(IllegalArgumentException::class.java, { parseChapterRange(bad, 10) }, bad)
        }
    }

    @Test fun txtReplacesPrivatelyAndReportsOnlyMissingNonVolumes() {
        val path = dir.resolve("new/sub/book.txt")
        val result = BookExporter.export(book, chapters, ExportFormat.TXT, path)
        assertEquals(ExportResult(ExportFormat.TXT, path, Files.size(path), 3, 1, listOf(2)), result)
        val text = Files.readString(path)
        assertTrue(text.startsWith("书*名\n\n作者：作者$special\n\n简介：简介$special"))
        assertTrue(text.contains("===== 卷#一 =====\n\n章[一]$special\n\n段落$special"))
        assertTrue(text.contains("空章\n\n末章\n\n末段"))
        assertFalse(text.contains(book.sourceUrl))
        if ("posix" in path.fileSystem.supportedFileAttributeViews()) {
            assertEquals("rw-------", PosixFilePermissions.toString(Files.getPosixFilePermissions(path)))
            assertEquals("rwx------", PosixFilePermissions.toString(Files.getPosixFilePermissions(path.parent)))
        }
        val partial = BookExporter.export(book, chapters, ExportFormat.TXT, path, "3-4")
        assertEquals(listOf(2), partial.missingChapters)
        assertEquals(0, partial.volumeCount)
        assertFalse(Files.readString(path).contains("段落"))
    }

    @Test fun markdownEscapesHeadingsAndBody() {
        val path = dir.resolve("out.md")
        BookExporter.export(book, chapters, ExportFormat.MARKDOWN, path, "-2")
        val text = Files.readString(path)
        assertTrue(text.startsWith("# 书\\*名"))
        assertTrue(text.contains("## 卷\\#一\n\n### 章\\[一\\]\\<\\&\\>"))
        assertTrue(text.contains("\\# link\\(x\\)"))
        assertFalse(text.contains("空章"))
    }

    @Test fun epubStoredMimeAndStrictXml() {
        val path = dir.resolve("out.epub")
        val result = BookExporter.export(book, chapters, ExportFormat.EPUB, path, "1-3")
        assertEquals(ExportResult(ExportFormat.EPUB, path, Files.size(path), 2, 1, listOf(2)), result)
        val entries = mutableMapOf<String, ByteArray>()
        ZipInputStream(Files.newInputStream(path)).use { zip ->
            val first = zip.nextEntry
            val mime = "application/epub+zip".toByteArray()
            assertEquals("mimetype", first.name)
            assertEquals(ZipEntry.STORED, first.method)
            assertEquals(mime.size.toLong(), first.size)
            assertEquals(first.size, first.compressedSize)
            assertEquals(CRC32().apply { update(mime) }.value, first.crc)
            assertArrayEquals(mime, zip.readBytes())
            while (true) {
                val entry = zip.nextEntry ?: break
                assertNull(entries.put(entry.name, zip.readBytes()))
            }
        }
        assertEquals(setOf("META-INF/container.xml", "OEBPS/content.opf", "OEBPS/nav.xhtml",
            "OEBPS/toc.ncx", "OEBPS/style.css", "OEBPS/chapter1.xhtml", "OEBPS/chapter2.xhtml",
            "OEBPS/chapter3.xhtml"), entries.keys)
        val parser = DocumentBuilderFactory.newNSInstance().newDocumentBuilder()
        val docs = entries.filterKeys { !it.endsWith(".css") }.mapValues { parser.parse(it.value.inputStream()) }
        val opf = docs.getValue("OEBPS/content.opf")
        assertEquals(book.author, opf.getElementsByTagName("dc:creator").item(0).textContent)
        assertEquals(3, opf.getElementsByTagName("itemref").length)
        assertEquals(3, docs.getValue("OEBPS/toc.ncx").getElementsByTagName("navPoint").length)
        assertEquals(chapters[1].title, docs.getValue("OEBPS/nav.xhtml").getElementsByTagName("a").item(1).textContent)
        val paragraphs = docs.getValue("OEBPS/chapter2.xhtml").getElementsByTagName("p")
        assertEquals("段落$special", paragraphs.item(0).textContent)
        assertEquals("# link(x)�", paragraphs.item(1).textContent)
        for (i in listOf(1, 3)) assertEquals(0, docs.getValue("OEBPS/chapter$i.xhtml").getElementsByTagName("p").length)
    }

    @Test fun failedExportsPreserveTargetAndCleanUp() {
        val path = Files.writeString(dir.resolve("old"), "original")
        assertThrows(IllegalArgumentException::class.java) { BookExporter.export(book, chapters, ExportFormat.TXT, path, "6") }
        assertThrows(java.io.IOException::class.java) { BookExporter.export(book, chapters, ExportFormat.EPUB, dir.resolve("blocked").also { Files.createDirectory(it) }) }
        assertEquals("original", Files.readString(path))
        assertEquals(2L, Files.list(dir).use { it.count() })
    }

    @Test fun rejectsSymlinks() {
        org.junit.jupiter.api.Assumptions.assumeTrue("posix" in dir.fileSystem.supportedFileAttributeViews())
        val link = Files.createSymbolicLink(dir.resolve("link"), dir)
        for (path in listOf(link, link.resolve("file"))) {
            assertThrows(IllegalArgumentException::class.java) { BookExporter.export(book, chapters, ExportFormat.TXT, path) }
        }
        assertTrue(Files.isSymbolicLink(link))
    }
}
