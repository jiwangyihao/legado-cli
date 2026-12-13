package android.webkit

import android.content.Context
import io.legado.app.help.http.CookieStore
import io.legado.app.help.http.WebPort
import java.net.CookieStore as Store

annotation class JavascriptInterface
object WebSettings { fun getDefaultUserAgent(context: Context) = WebPort.userAgent() }
class CookieManager private constructor() {
    companion object {
        private val manager = CookieManager()
        fun getInstance() = manager
    }
    val cookies: Store = java.net.CookieManager().cookieStore
    fun removeSessionCookies(callback: ((Boolean) -> Unit)?) {
        var removed = false
        for (uri in cookies.urIs) for (cookie in cookies.get(uri)) {
            if (cookie.maxAge == -1L && cookies.remove(uri, cookie)) removed = true
        }
        callback?.invoke(removed)
    }
    fun setCookie(url: String, header: String) {
        java.net.HttpCookie.parse(header).forEach { cookies.add(java.net.URI(url), it) }
    }
}
