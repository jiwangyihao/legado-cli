package io.legado.app.help

object RuleBigDataHelp {
    private fun save(key: String, value: String?) {
        if (value == null) CacheManager.delete(key) else CacheManager.put(key, value)
    }
    fun getBookVariable(url: String, key: String) = CacheManager.get("book:$url:$key")
    fun putBookVariable(url: String, key: String, value: String?) = save("book:$url:$key", value)
    fun getChapterVariable(book: String, url: String, key: String) = CacheManager.get("chapter:$book:$url:$key")
    fun putChapterVariable(book: String, url: String, key: String, value: String?) = save("chapter:$book:$url:$key", value)
}
object DirectLinkUpload { fun getExpiryDate(): Int = legado.unsupported("DirectLinkUpload") }
