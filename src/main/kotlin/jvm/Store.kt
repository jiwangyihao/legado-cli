package io.legado.app.data

import io.legado.app.data.entities.*
import java.util.concurrent.ConcurrentHashMap

object appDb {
    val cacheDao = Table<String, Cache> { it.key }
    val cookieDao = Table<String, Cookie> { it.url }
    val bookDao = Table<String, Book> { it.bookUrl }
    val bookSourceDao = Sources()
    val bookChapterDao = Chapters()
    val replaceRuleDao = Table<Long, ReplaceRule> { it.id }
}
open class Table<K: Any, V: Any>(private val key: (V) -> K) {
    val entries = ConcurrentHashMap<K, V>()
    fun insert(value: V) { entries[key(value)] = value }
    fun update(value: V) = insert(value)
    operator fun get(id: K) = entries[id]
    fun has(id: K) = entries.containsKey(id)
    fun delete(id: K) { entries.remove(id) }
    @JvmName("deleteEntity") fun delete(value: V) { delete(key(value)) }
    fun deleteOkHttp() = entries.clear()
}
class Sources : Table<String, BookSource>({ it.bookSourceUrl }) {
    fun getBookSource(url: String) = get(url)
}
class Chapters : Table<Pair<String, Int>, BookChapter>({ it.bookUrl to it.index }) {
    fun getChapter(url: String, index: Int) = get(url to index)
    fun getChapterList(url: String) = entries.values.filter { it.bookUrl == url }.sortedBy { it.index }
}
