package io.legado.app.utils

fun android.webkit.CookieManager.removeCookie(url: String) {
    val uri = java.net.URI(url)
    cookies.get(uri).forEach { cookies.remove(uri, it) }
}
