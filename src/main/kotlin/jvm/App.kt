package io.legado.app.constant

import java.text.SimpleDateFormat
import java.util.UUID

object AppConst {
    const val UA_NAME = "User-Agent"
    val androidId by lazy { UUID.randomUUID().toString().replace("-", "").take(16) }
    val dateFormat get() = SimpleDateFormat("yyyy-MM-dd HH:mm:ss")
}
// Never retain script output or throwable text. Only count events.
object AppLog {
    private val count = java.util.concurrent.atomic.AtomicInteger()
    fun put(message: String?, error: Throwable? = null) { count.incrementAndGet() }
    fun putDebug(message: String?) { count.incrementAndGet() }
}
