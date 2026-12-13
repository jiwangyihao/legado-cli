package io.legado.app.help.config

import android.content.Context

object AppConfig {
    const val userAgent = "legado-cli/1"
    const val isCronet = false
    const val adaptSpecialStyle = false
    const val chineseConverterType = 0
    const val replaceEnableDefault = false
    const val tocCountWords = false
    const val threadCount = 1
    val themeMode: String? = null
}
object ReadBookConfig {
    const val pageAnim = 0
    val durConfig get() = mapOf("pageAnim" to pageAnim)
}
object ThemeConfig {
    fun getDurConfig(context: Context): Map<String,Any?> = legado.unsupported("Android.theme")
}
