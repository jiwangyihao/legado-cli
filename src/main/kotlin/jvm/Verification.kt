package io.legado.app.help.source

import io.legado.app.data.entities.BaseSource
import legado.unsupported

object SourceHelp {
    fun openVideoPlayer(source: BaseSource?, url: String, title: String, floating: Boolean): Unit = unsupported("Android.video")
}
object SourceVerificationHelp {
    fun startBrowser(source: BaseSource?, url: String, title: String, html: String?): Unit = unsupported("startBrowser")
    fun getVerificationResult(source: BaseSource?, url: String, title: String, browser: Boolean,
                              refetch: Boolean = false, html: String? = null): Pair<String,String> = unsupported("interactiveVerification")
}
