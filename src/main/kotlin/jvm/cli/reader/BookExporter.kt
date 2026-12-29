package legado.reader

import legado.createPrivateDir
import legado.createPrivateTempFile
import java.io.Writer
import java.nio.file.AtomicMoveNotSupportedException
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.Path
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.nio.file.StandardOpenOption.WRITE
import java.time.Instant
import java.time.temporal.ChronoUnit
import java.util.UUID
import java.util.zip.CRC32
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

enum class ExportFormat {
    TXT, MARKDOWN, EPUB;

    companion object {
        fun parse(value: String): ExportFormat = when (value.lowercase()) {
            "txt" -> TXT
            "md", "markdown" -> MARKDOWN
            "epub" -> EPUB
            else -> throw IllegalArgumentException("Expected txt, md, markdown or epub")
        }
    }
}

data class ExportBook(
    val id: String, val name: String, val author: String = "", val intro: String = "",
    val sourceName: String = "", val sourceUrl: String = "", val kind: String = ""
)

data class ExportChapter(
    val index: Int, val title: String, val url: String = "",
    val isVolume: Boolean = false, val text: String = ""
)

data class ExportResult(
    val format: ExportFormat, val path: Path, val bytes: Long,
    val chapterCount: Int, val volumeCount: Int, val missingChapters: List<Int>
)

fun parseChapterRange(spec: String?, total: Int): IntRange {
    require(total >= 0) { "Negative chapter count" }
    if (spec == null || spec == "all") return 1..total
    require(spec != "-" && spec.matches(Regex("[0-9]+|[0-9]*-[0-9]*"))) { "Invalid chapter range" }
    val start = spec.substringBefore('-').ifEmpty { "1" }.toIntOrNull()
    val end = spec.substringAfter('-').ifEmpty { total.toString() }.toIntOrNull()
    require(start != null && end != null && start in 1..total && end in start..total) {
        "Chapter range must be ordered and within 1..$total"
    }
    return start..end
}

object BookExporter {
    fun parseChapterRange(spec: String?, total: Int) = legado.reader.parseChapterRange(spec, total)

    /** Ranges address TOC positions, including volumes. Missing entries retain their original cache indices. */
    fun export(
        book: ExportBook, chapters: List<ExportChapter>, format: ExportFormat,
        output: Path, rangeSpec: String? = null
    ): ExportResult {
        val range = parseChapterRange(rangeSpec, chapters.size)
        require(!range.isEmpty()) { "Cannot export an empty TOC" }
        val selected = chapters.subList(range.first - 1, range.last)
        val volumes = selected.count { it.isVolume }
        val missing = selected.filter { !it.isVolume && it.text.isBlank() }.map { it.index }
        val target = output.toAbsolutePath()
        val parent = requireNotNull(target.parent)
        var component: Path? = target
        while (component != null) {
            require(!Files.isSymbolicLink(component)) { "Symlink in export path" }
            component = component.parent
        }
        createPrivateDir(parent)
        val tmp = createPrivateTempFile(parent, ".export-", ".tmp")
        try {
            Files.newOutputStream(tmp, WRITE, NOFOLLOW_LINKS).buffered().use { stream ->
                when (format) {
                    ExportFormat.EPUB -> ZipOutputStream(stream).use { it.epub(book, selected) }
                    else -> stream.bufferedWriter().use { it.render(book, selected, format == ExportFormat.MARKDOWN) }
                }
            }
            val bytes = Files.size(tmp)
            try {
                Files.move(tmp, target, ATOMIC_MOVE, REPLACE_EXISTING)
            } catch (_: AtomicMoveNotSupportedException) {
                Files.move(tmp, target, REPLACE_EXISTING)
            }
            return ExportResult(format, output, bytes, selected.size - volumes, volumes, missing)
        } finally {
            Files.deleteIfExists(tmp)
        }
    }
}

private fun Writer.render(book: ExportBook, chapters: List<ExportChapter>, md: Boolean) {
    fun line(text: String, prefix: String = "") {
        if (md) append(prefix)
        for (c in text) {
            if (md && c in "\\`*_{}[]()#+-.!|~<>&") append('\\')
            append(c)
        }
        append("\n\n")
    }
    fun heading(text: String, prefix: String) = line(text.replace('\r', ' ').replace('\n', ' '), prefix)
    fun paragraphs(text: String) = text.lineSequence().filter { it.isNotBlank() }.forEach { line(it) }
    heading(book.name, "# ")
    if (book.author.isNotBlank()) heading("作者：${book.author}", "")
    if (book.intro.isNotBlank()) paragraphs("简介：${book.intro}")
    for (chapter in chapters) {
        if (chapter.isVolume) {
            heading(if (md) chapter.title else "===== ${chapter.title} =====", "## ")
        } else {
            heading(chapter.title, "### ")
            paragraphs(chapter.text)
        }
    }
}

// XML 1.0 excludes most C0 controls and isolated surrogates, even as character references.
private fun String.xml() = buildString {
    this@xml.codePoints().forEach { cp ->
        when (cp) {
            38 -> append("&amp;")
            60 -> append("&lt;")
            62 -> append("&gt;")
            34 -> append("&quot;")
            39 -> append("&apos;")
            9, 10, 13, in 32..0xD7FF, in 0xE000..0xFFFD, in 0x10000..0x10FFFF -> appendCodePoint(cp)
            else -> append('�')
        }
    }
}

private fun ZipOutputStream.epub(book: ExportBook, chapters: List<ExportChapter>) {
    val mime = "application/epub+zip".toByteArray()
    putNextEntry(ZipEntry("mimetype").apply {
        method = ZipEntry.STORED
        size = mime.size.toLong()
        compressedSize = size
        crc = CRC32().apply { update(mime) }.value
    })
    write(mime)
    closeEntry()

    fun entry(name: String, content: String) {
        putNextEntry(ZipEntry(name))
        write(content.toByteArray())
        closeEntry()
    }
    entry("META-INF/container.xml", """
        <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
          <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
        </container>
    """.trimIndent())
    entry("OEBPS/style.css", "body { line-height: 1.6; } p { text-indent: 2em; white-space: pre-wrap; }")
    val title = book.name.xml()
    val uid = book.id.ifBlank { "urn:uuid:${UUID.randomUUID()}" }.xml()
    fun page(name: String, label: String, body: String) = entry("OEBPS/$name.xhtml", """
        <html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh">
          <head><title>$label</title><link rel="stylesheet" type="text/css" href="style.css"/></head>
          <body>$body</body>
        </html>
    """.trimIndent())
    val manifest = StringBuilder()
    val spine = StringBuilder()
    val nav = StringBuilder()
    val ncx = StringBuilder()
    chapters.forEachIndexed { i, chapter ->
        val id = "chapter${i + 1}"
        val label = chapter.title.ifBlank { "第${i + 1}节" }.xml()
        val body = buildString {
            append("<h1>$label</h1>")
            if (!chapter.isVolume) chapter.text.lineSequence().filter { it.isNotBlank() }.forEach {
                append("<p>${it.xml()}</p>")
            }
        }
        page(id, label, body)
        manifest.append("""<item id="$id" href="$id.xhtml" media-type="application/xhtml+xml"/>""")
        spine.append("""<itemref idref="$id"/>""")
        nav.append("""<li><a href="$id.xhtml">$label</a></li>""")
        ncx.append("""<navPoint id="$id" playOrder="${i + 1}"><navLabel><text>$label</text></navLabel>
            <content src="$id.xhtml"/></navPoint>""")
    }
    page("nav", title, """<nav epub:type="toc"><h1>$title</h1><ol>$nav</ol></nav>""")
    entry("OEBPS/toc.ncx", """
        <ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
          <head><meta name="dtb:uid" content="$uid"/><meta name="dtb:depth" content="1"/>
            <meta name="dtb:totalPageCount" content="0"/><meta name="dtb:maxPageNumber" content="0"/></head>
          <docTitle><text>$title</text></docTitle><navMap>$ncx</navMap>
        </ncx>
    """.trimIndent())
    entry("OEBPS/content.opf", """
        <package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
          <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
            <dc:identifier id="uid">$uid</dc:identifier><dc:title>$title</dc:title><dc:language>zh</dc:language>
            <dc:creator>${book.author.xml()}</dc:creator><dc:description>${book.intro.xml()}</dc:description>
            <meta property="dcterms:modified">${Instant.now().truncatedTo(ChronoUnit.SECONDS)}</meta>
          </metadata>
          <manifest>
            <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
            <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
            <item id="css" href="style.css" media-type="text/css"/>
            $manifest
          </manifest>
          <spine toc="ncx">$spine</spine>
        </package>
    """.trimIndent())
}
