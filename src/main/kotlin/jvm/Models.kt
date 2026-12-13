package io.legado.app.model

import io.legado.app.constant.AppLog
import io.legado.app.data.entities.Book

object AudioPlay
object ReadBook { var book: Book? = null }
object Debug {
    val callback: Any? = null
    fun log(message: String?) = AppLog.putDebug(message)
    fun log(tag: String?, message: String?, log: Boolean = true, state: Int = 0) {
        if (log) AppLog.putDebug(message)
    }
}
