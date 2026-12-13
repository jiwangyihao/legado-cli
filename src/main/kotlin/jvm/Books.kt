package io.legado.app.help.book

import io.legado.app.constant.AppPattern
import io.legado.app.constant.BookType
import io.legado.app.data.entities.*
import io.legado.app.help.CacheManager

val Book.isImage get() = type and BookType.image != 0
val Book.isAudio get() = type and BookType.audio != 0
val Book.isVideo get() = type and BookType.video != 0
val Book.isWebFile get() = type and BookType.webFile != 0
val Book.isEpub get() = isWebFile && bookUrl.endsWith(".epub", true)
val Book.isOnLineTxt get() = isWebFile && bookUrl.endsWith(".txt", true)
fun Book.simulatedTotalChapterNum() = totalChapterNum
fun Book.getFolderNameNoCache() = io.legado.app.utils.MD5Utils.md5Encode(bookUrl)

object BookHelp {
    fun formatBookName(name: String) = name.replace(AppPattern.nameRegex, "").trim { it <= ' ' }
    fun formatBookAuthor(author: String) = author.replace(AppPattern.authorRegex, "").trim { it <= ' ' }
    fun getDurChapter(index: Int, title: String?, list: List<BookChapter>, n: Int): Int = legado.unsupported("bookshelf.migrate")
    fun saveContent(source: BookSource, book: Book, chapter: BookChapter, content: String) =
        CacheManager.putMemory("content:${book.bookUrl}:${chapter.url}", content)
}
object ContentProcessor {
    fun get(book: Book) = this
    fun get(name: String, origin: String) = this
    fun getTitleReplaceRules() = io.legado.app.data.appDb.replaceRuleDao.entries.values.filter { it.isEnabled }
}
