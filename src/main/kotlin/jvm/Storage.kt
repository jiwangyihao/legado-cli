package io.legado.app.utils

import android.content.Context
import io.legado.app.constant.AppLog
import io.legado.app.data.entities.BookChapter
import io.legado.app.data.entities.ReplaceBook
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.map
import splitties.init.appCtx
import java.io.File
import java.util.concurrent.ConcurrentHashMap
import legado.unsupported

val isMainThread = false // JVM worker, never the Android UI thread
val Throwable.stackTraceStr get() = javaClass.simpleName
fun Throwable.printOnDebug() = AppLog.put(javaClass.simpleName)
object DebugLog { fun e(message: String, error: Throwable) = AppLog.put(message, error) }
fun Context.toastOnUi(message: String) = AppLog.putDebug(message)
fun Context.longToastOnUi(message: String) = AppLog.putDebug(message)
class Intent {
    var data: android.net.Uri? = null
    fun putExtra(key: String, value: Any?): Unit = unsupported("Android.Intent")
}
fun <T> Context.startActivity(configure: Intent.() -> Unit): Unit = unsupported("Android.startActivity")
val Context.externalCache: File get() = cacheDir.resolve("files").apply { mkdirs() }
fun File.createFileReplace() { parentFile.mkdirs(); delete(); createNewFile() }
fun <T, R> Flow<T>.mapAsync(concurrency: Int, block: suspend (T) -> R): Flow<R> {
    require(concurrency == 1)
    return map(block)
}
fun String.replace(name: String, regex: Regex, replacement: String, timeout: Long, chapter: BookChapter,
                   book: ReplaceBook?): String = unsupported("personalTitleRules")
object ACache {
    private val spaces = ConcurrentHashMap<String, Space>()
    fun get(name: Any = "default") = spaces.computeIfAbsent(name.toString()) { Space() }
    class Space {
        private val data = ConcurrentHashMap<String, Pair<Long, Any>>()
        fun put(key: String, value: Any, seconds: Int = 0) {
            data[key] = (if (seconds <= 0) Long.MAX_VALUE else System.currentTimeMillis() + seconds * 1000L) to value
        }
        private fun value(key: String) = data[key]?.takeIf { it.first > System.currentTimeMillis() }?.second
        fun getAsString(key: String) = value(key) as? String
        fun getAsBinary(key: String) = value(key) as? ByteArray
        fun remove(key: String) { data.remove(key) }
    }
}
object FileUtils {
    fun getCachePath() = appCtx.externalCache.path
    fun getPath(dir: File, name: String): String {
        val file = File(dir, name).canonicalFile
        if (file.parentFile != appCtx.externalCache) unsupported("file.outsideCache")
        return file.path
    }
    fun createFolderIfNotExist(path: String) = File(path).apply { mkdirs() }
    fun delete(file: File, recursive: Boolean): Boolean {
        if (!file.canonicalFile.toPath().startsWith(appCtx.externalCache.toPath())) unsupported("file.outsideCache")
        return if (recursive) file.deleteRecursively() else file.delete()
    }
    fun delete(path: String) = delete(File(path), true)
}
object UrlUtil { fun getSuffix(url: String) = url.substringBefore('?').substringAfterLast('.', "bin") }
object ArchiveUtils {
    const val TEMP_FOLDER_NAME = "archives"
    fun deCompress(file: String): Unit = unsupported("Android.libarchive")
}
