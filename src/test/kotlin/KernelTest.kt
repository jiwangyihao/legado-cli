package legado

import com.script.rhino.RhinoClassShutter
import com.script.rhino.RhinoScriptEngine
import io.legado.app.model.analyzeRule.*
import io.legado.app.data.entities.BookSource
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.Assertions.*
import org.junit.jupiter.api.Test
import java.awt.Font
import java.nio.ByteBuffer

class KernelTest {
    @Test fun exploreIndexesOnlyDestinations() = runBlocking {
        val source = BookSource(bookSourceUrl = "https://explore.example.org", exploreUrl = """
            @js:JSON.stringify([{title:'Section',url:null},{title:'Latest',url:'/latest'},
                {title:'More',url:'  '},{title:'Popular',url:'/popular'}])
        """.trimIndent())
        assertEquals("/latest", source.exploreUrlAt(0))
        assertEquals("/popular", source.exploreUrlAt(1))
        assertNull(source.exploreUrlAt(2))
    }

    @Test fun engine() {
        val rule = AnalyzeRule().setContent("<b>book</b>")
        assertTrue(RhinoClassShutter.visibleToScripts("java.lang.String"))
        assertFalse(RhinoClassShutter.visibleToScripts("java.lang.Runtime"))
        assertEquals("book!", rule.getString("tag.b@text@js:result + '!'"))
        assertEquals("YQ==", rule.evalJS("java.base64Encode('a')").toString())
        println("${RhinoScriptEngine::class.java.protectionDomain.codeSource.location} Rhino ${org.mozilla.javascript.Context::class.java.protectionDomain.codeSource.location}")
    }
    @Test fun dialects() {
        val html = "<div><a href='/x'>Title</a></div>"
        val rule = AnalyzeRule().setContent(html)
        assertEquals("Title", rule.getString("tag.a@text"))
        assertEquals("Title", rule.getString("//a/text()"))
        assertEquals("Title", rule.setContent("""{"title":"Title"}""").getString("$.title"))
        assertEquals(listOf("id=23", "23"), AnalyzeByRegex.getElement("id=23", arrayOf("id=([0-9]+)")))
    }
    @Test fun backgroundFrameDoesNotHideChallenges() {
        val budget = Budget(Options(arrayOf("replay", "source.json")))
        val frame = """<iframe src="https://www.google.com/recaptcha/api2/aframe" width="0" height="0"></iframe>"""
        val page = "<article>Chapter one</article>" + frame
        assertNull(budget.checkRestricted(200, page))
        assertNull(budget.checkRestricted(200, "<IFRAME height=0 src='/recaptcha/enterprise/aframe?a=1' width='0'>"))
        for (status in listOf(401, 403, 407, 429)) assertNotNull(budget.checkRestricted(status, page))
        assertEquals("CHALLENGE_REQUIRED", budget.checkRestricted(200, page, challenge = true))
        for (marker in listOf("<div class='g-recaptcha'>", frame.replace("aframe", "anchor"),
            frame.replace("aframe", "bframe"), frame.replace("width=\"0\"", "width=\"300\""),
            frame.replace("height=", "data-height="), frame.replace("<iframe", "<iframe class='g-recaptcha'"),
            "<div class='h-captcha'>", "<div class='cf-turnstile'>", "<form action='/captcha'>",
            "搜索验证", "请输入图片中的验证码", "滑块验证", "geetest")) {
            assertEquals("CHALLENGE_REQUIRED", budget.checkRestricted(200, page + marker), marker)
        }
    }
    @Test fun sessionSyncPrefersFreshCookieOverStaleDuplicate() {
        val nowSec = System.currentTimeMillis() / 1000.0
        val fresh = com.google.gson.JsonObject().apply {
            addProperty("name", "cf_clearance")
            addProperty("value", "FRESH_CF")
            addProperty("domain", ".bilinovel.com")
            addProperty("path", "/")
            addProperty("expires", nowSec + 172800.0)
            addProperty("httpOnly", true)
            addProperty("secure", true)
        }
        val stale = com.google.gson.JsonObject().apply {
            addProperty("name", "cf_clearance")
            addProperty("value", "STALE_CF")
            addProperty("domain", "bilinovel.com")
            addProperty("path", "/")
            addProperty("expires", nowSec + 86400.0)
            addProperty("httpOnly", true)
            addProperty("secure", true)
        }
        Session.sync("https://www.bilinovel.com/search.html", listOf(fresh, stale))
        val out = Session.outgoing("https://www.bilinovel.com/search.html").filter { it.str("name") == "cf_clearance" }
        assertEquals(1, out.size)
        assertEquals("FRESH_CF", out[0].str("value"))
        val jarMap = io.legado.app.help.http.CookieStore.cookieToMap(
            io.legado.app.help.http.CookieStore.getCookie("https://www.bilinovel.com/search.html"))
        assertEquals("FRESH_CF", jarMap["cf_clearance"])
    }
    @Test fun browserFirstOnlyForInteractiveLiveGets() {
        fun search(vararg args: String) = Options(arrayOf("search", "source.json", "--query", "book", *args))
        val interactive = search("--live", "--interactive-browser")
        assertTrue(interactive.browserFirst("GET"))
        assertFalse(interactive.browserFirst("POST"))
        assertFalse(interactive.browserFirst("HEAD"))
        assertFalse(search("--live").browserFirst("GET"))
        assertFalse(search("--fixture", "probe.json", "--interactive-browser").browserFirst("GET"))
    }
    @Test fun browserFirstChargesEachNavigationBeforeDispatch() {
        val budget = Budget(Options(arrayOf("search", "source.json", "--query", "book", "--live", "--interactive-browser", "--max-requests", "3")))
        fun navigate(path: String) = budget.admitBrowserFirst(
            okhttp3.Request.Builder().url("https://example.org/$path").build(), js = false, redirect = false)
        for (path in listOf("search", "detail", "chapter")) navigate(path)!!.close()
        assertEquals(3, budget.counts["usedRequests"])
        val previous = Guard.failure
        try {
            assertEquals("BUDGET_EXCEEDED", assertThrows(Stop::class.java) { navigate("next") }.code)
        } finally {
            Guard.failure = previous
        }
    }
    @Test fun interactiveCallTimeoutAndLiveKeepAlive() {
        assertEquals(0L, Transport.liveCallTimeoutMs(interactive = true, timeoutMs = 20000))
        assertEquals(20000L, Transport.liveCallTimeoutMs(interactive = false, timeoutMs = 20000))
        // Verify OkHttp RealCall timeout can be cleared mid-interceptor without aborting long interactive waits.
        val srv = com.sun.net.httpserver.HttpServer.create(java.net.InetSocketAddress("127.0.0.1", 0), 0)
        var sawConnectionClose = false
        srv.createContext("/ok") { ex ->
            sawConnectionClose = ex.requestHeaders.getFirst("Connection")?.equals("close", ignoreCase = true) == true
            val body = "ok".toByteArray()
            ex.sendResponseHeaders(200, body.size.toLong())
            ex.responseBody.use { it.write(body) }
        }
        srv.start()
        try {
            val interactiveClient = okhttp3.OkHttpClient.Builder()
                .callTimeout(Transport.liveCallTimeoutMs(interactive = true, timeoutMs = 150), java.util.concurrent.TimeUnit.MILLISECONDS)
                .readTimeout(150, java.util.concurrent.TimeUnit.MILLISECONDS)
                .addInterceptor { chain ->
                    Thread.sleep(250)
                    chain.proceed(chain.request())
                }
                .build()
            val req = okhttp3.Request.Builder().url("http://127.0.0.1:${srv.address.port}/ok").build()
            interactiveClient.newCall(req).execute().use { res ->
                assertEquals(200, res.code)
                assertEquals("ok", res.body.string())
            }
            assertFalse(sawConnectionClose)
            val boundedClient = okhttp3.OkHttpClient.Builder()
                .callTimeout(Transport.liveCallTimeoutMs(interactive = false, timeoutMs = 150), java.util.concurrent.TimeUnit.MILLISECONDS)
                .addInterceptor { chain ->
                    Thread.sleep(250)
                    chain.proceed(chain.request())
                }
                .build()
            assertThrows(java.io.InterruptedIOException::class.java) {
                boundedClient.newCall(req).execute().close()
            }
        } finally {
            srv.stop(0)
        }
    }
    @Test fun syntheticFont() {
        val bytes = triangleFont()
        val independent = Font.createFont(Font.TRUETYPE_FONT, bytes.inputStream())
        assertEquals(2, independent.numGlyphs)
        assertTrue(independent.canDisplay('A'))
        val font = requireNotNull(AnalyzeRule().queryTTF(bytes, false))
        assertEquals(1, font.getGlyfIdByUnicode(65))
        val outline = "0,0|50,100|50,-100"
        assertEquals(outline, font.getGlyfByUnicode(65))
        assertEquals(65, font.getUnicodeByGlyf(outline))
        assertNull(font.getGlyfByUnicode(66))
        println("QueryTTF ${bytes.size} B U+0041 -> 1 -> $outline -> U+0041")
    }
    @Test fun noProxySocketFactoryAvoidsRecursiveSocksLookup() {
        val srv = com.sun.net.httpserver.HttpServer.create(java.net.InetSocketAddress("127.0.0.1", 0), 0)
        srv.createContext("/ping") { ex ->
            val body = "pong".toByteArray()
            ex.sendResponseHeaders(200, body.size.toLong())
            ex.responseBody.use { it.write(body) }
        }
        srv.start()
        val port = srv.address.port
        val previousSelector = java.net.ProxySelector.getDefault()
        val socketLookups = java.util.Collections.synchronizedList(mutableListOf<java.net.URI>())
        val poisoned = object : java.net.ProxySelector() {
            override fun select(uri: java.net.URI): List<java.net.Proxy> {
                if (uri.scheme.equals("socket", ignoreCase = true)) {
                    socketLookups += uri
                    return listOf(java.net.Proxy(java.net.Proxy.Type.SOCKS, java.net.InetSocketAddress.createUnresolved("127.0.0.1", 1)))
                }
                return listOf(java.net.Proxy.NO_PROXY)
            }
            override fun connectFailed(uri: java.net.URI, sa: java.net.SocketAddress, ioe: java.io.IOException) = Unit
        }
        try {
            java.net.ProxySelector.setDefault(poisoned)
            val factory = Transport.noProxySocketFactory
            val loopback = java.net.InetAddress.getByName("127.0.0.1")
            factory.createSocket().use { s -> s.connect(java.net.InetSocketAddress(loopback, port)) }
            factory.createSocket("127.0.0.1", port).use { s -> assertTrue(s.isConnected) }
            factory.createSocket("127.0.0.1", port, loopback, 0).use { s -> assertTrue(s.isConnected) }
            factory.createSocket(loopback, port).use { s -> assertTrue(s.isConnected) }
            factory.createSocket(loopback, port, loopback, 0).use { s -> assertTrue(s.isConnected) }
            val client = Transport.newBaseBuilder(live = false, interactiveBrowser = false, timeoutMs = 5000).build()
            assertSame(factory, client.socketFactory)
            assertEquals(java.net.Proxy.NO_PROXY, client.proxy)
            val req = okhttp3.Request.Builder().url("http://127.0.0.1:$port/ping").build()
            client.newCall(req).execute().use { res ->
                assertEquals(200, res.code)
                assertEquals("pong", res.body.string())
            }
            val liveClient = Transport.newBaseBuilder(live = true, interactiveBrowser = false, timeoutMs = 5000).build()
            assertSame(factory, liveClient.socketFactory)
            assertNull(liveClient.proxy)
            assertNotNull(liveClient.proxySelector)
            liveClient.newCall(req).execute().use { res ->
                assertEquals(200, res.code)
                assertEquals("pong", res.body.string())
            }
            assertTrue(socketLookups.isEmpty(), "Unexpected socket:// proxy lookups: $socketLookups")
        } finally {
            java.net.ProxySelector.setDefault(previousSelector)
            srv.stop(0)
        }
    }
}

// Two glyphs: .notdef (empty) and an original, clockwise, on-curve triangle.
private fun triangleFont(): ByteArray {
    fun words(vararg values: Int) = ByteBuffer.allocate(2 * values.size).apply {
        for (value in values) putShort(value.toShort())
    }.array()
    val name = "Triangle".toByteArray(Charsets.UTF_16BE)
    val tables = sortedMapOf(
        "OS/2" to ByteBuffer.allocate(78).apply {
            putShort(2, 120); putShort(4, 400); putShort(6, 5); putShort(62, 64)
            putShort(64, 65); putShort(66, 65); putShort(68, 800); putShort(70, -200)
            putShort(74, 800); putShort(76, 200)
        }.array(),
        "cmap" to words(0,1, 3,1,0,12, 4,32,0,4,4,1,0, 65,65535,0, 65,65535, -64,1,0,0),
        "glyf" to words(1,0,0,100,100,2,0) + byteArrayOf(0x31,0x37,0x17,50,50,100,100,0),
        "head" to words(1,0,1,0,0,0,0x5f0f,0x3cf5,3,1000,0,0,0,0,0,0,0,0,0,0,100,100,0,8,2,0,0),
        "hhea" to words(1,0,800,-200,0,120,0,20,100,1,0,0,0,0,0,0,0,2),
        "hmtx" to words(120,0,120,0),
        "loca" to words(0,0,11),
        "maxp" to words(1,0,2,3,1,0,0,1,0,0,0,0,0,0,0,0),
        "name" to words(0,3,42) + listOf(1,4,6).flatMap { words(3,1,0x409,it,name.size,0).toList() }.toByteArray() + name,
        "post" to words(3,0) + ByteArray(28)
    )
    fun padded(n: Int) = (n + 3) and -4
    fun sum(b: ByteBuffer) = (0 until b.capacity() step 4).sumOf { b.getInt(it) }
    var offset = 12 + 16 * tables.size
    val buf = ByteBuffer.allocate(offset + tables.values.sumOf { padded(it.size) })
    buf.put(words(1,0,tables.size,128,3,32))
    var adjustment = 0
    for ((tag, data) in tables) {
        if (tag == "head") adjustment = offset + 8
        val block = ByteBuffer.wrap(data.copyOf(padded(data.size)))
        buf.put(tag.toByteArray()).putInt(sum(block)).putInt(offset).putInt(data.size)
        buf.put(offset, block.array())
        offset += block.capacity()
    }
    buf.putInt(adjustment, 0xb1b0afba.toInt() - sum(buf))
    return buf.array()
}
