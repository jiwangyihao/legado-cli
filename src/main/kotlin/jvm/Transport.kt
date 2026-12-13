package io.legado.app.help.http

import okhttp3.OkHttpClient
import javax.net.ssl.SSLSocketFactory
import legado.unsupported

object SSLHelper {
    val unsafeSSLSocketFactory get() = SSLSocketFactory.getDefault() as SSLSocketFactory
}
val okHttpClient: OkHttpClient get() = legado.Transport.client()
fun getProxyClient(proxy: String?): OkHttpClient = if (proxy.isNullOrBlank()) okHttpClient else unsupported("proxy")

class BackstageWebView(
    val url: String?, val html: String? = null, val javaScript: String? = null,
    val headerMap: Map<String, String>? = null, val tag: String? = null,
    val sourceRegex: String? = null, val overrideUrlRegex: String? = null,
    val cacheFirst: Boolean = false, val delayTime: Long = 0, val timeout: Long = 20000,
    val result: String? = null, val isRule: Boolean = false
) {
    suspend fun getStrResponse(): StrResponse = WebPort.load(this)
}
object WebPort {
    fun userAgent() = legado.Browser.userAgent()
    fun load(view: BackstageWebView) = legado.Browser.load(view)
}
