package legado


import com.google.gson.JsonObject
import com.script.rhino.rhinoContextOrNull
import io.legado.app.help.http.CookieManager
import io.legado.app.utils.EncodingDetect
import okhttp3.*
import okhttp3.Headers
import okhttp3.Request
import okhttp3.Response
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.ResponseBody.Companion.toResponseBody
import java.io.*
import java.net.*
import java.security.Permission
import java.util.concurrent.TimeUnit
import javax.net.SocketFactory

// A raw socket or DNS lookup from a rule is never a second egress path. Pinned to JDK 21.
private object Egress : SecurityManager() {
    // OkHttp 5 can move a connect onto its fast-fallback worker.
    private val ports = java.util.concurrent.ConcurrentHashMap<Int, java.util.concurrent.atomic.AtomicInteger>()
    fun proceed(chain: Interceptor.Chain, request: Request): Response {
        val admittedPorts = linkedSetOf(request.url.port)
        if (Transport.budget.args.live) {
            val h = request.url.host.lowercase()
            if (h != "127.0.0.1" && h != "localhost" && h != "::1") {
                runCatching { ProxySelector.getDefault()?.select(request.url.toUri()) }.getOrNull()?.forEach { proxy ->
                    if (proxy.type() != Proxy.Type.DIRECT) {
                        (proxy.address() as? InetSocketAddress)?.port?.takeIf { it > 0 }?.let { admittedPorts += it }
                    }
                }
            }
        }
        admittedPorts.forEach { p -> ports.computeIfAbsent(p) { java.util.concurrent.atomic.AtomicInteger() }.incrementAndGet() }
        try { return chain.proceed(request) } finally { admittedPorts.forEach { p -> ports.getValue(p).decrementAndGet() } }
    }
    override fun checkPermission(p: Permission) {
        if (p.name == "setSecurityManager" || p.name == "setFactory") unsupported("JVM.security")
    }
    override fun checkConnect(host: String, port: Int) {
        if (port == -1 && (host == "127.0.0.1" || host == "0:0:0:0:0:0:0:1" || host == "::1")) return
        val admitted = if (port == -1) ports.values.any { it.get() > 0 } else (ports[port]?.get() ?: 0) > 0
        if (!admitted || classContext.none { it.name.startsWith("okhttp3.internal.connection.") }) unsupported("unmediatedNetwork")
    }
    override fun checkConnect(host: String, port: Int, context: Any?) = checkConnect(host,port)
    override fun checkExec(cmd: String) {
        if (!Browser.isAllowedExec(cmd)) unsupported("process")
    }
}

object Transport {
    lateinit var budget: Budget
    private lateinit var responses: JsonObject
    lateinit var origin: String
    internal val noProxySocketFactory: SocketFactory = NoProxySocketFactory
    internal fun newBaseBuilder(live: Boolean, interactiveBrowser: Boolean, timeoutMs: Int): OkHttpClient.Builder =
        OkHttpClient.Builder().followRedirects(false).followSslRedirects(false)
            .fastFallback(false).retryOnConnectionFailure(false)
            // Use Socket(Proxy.NO_PROXY) so JDK SocksSocketImpl does not re-query DefaultProxySelector on socket://127.0.0.1:port.
            .socketFactory(noProxySocketFactory)
            .apply {
                if (!live) proxy(Proxy.NO_PROXY)
                else proxySelector(object : ProxySelector() {
                    private val sys = ProxySelector.getDefault()
                    override fun select(uri: URI): List<Proxy> {
                        val h = uri.host?.lowercase().orEmpty()
                        if (h == "127.0.0.1" || h == "localhost" || h == "::1" || h == "[::1]") return listOf(Proxy.NO_PROXY)
                        return sys?.select(uri)?.takeIf { it.isNotEmpty() } ?: listOf(Proxy.NO_PROXY)
                    }
                    override fun connectFailed(uri: URI, sa: SocketAddress, ioe: IOException) {
                        sys?.connectFailed(uri, sa, ioe)
                    }
                })
            }
            .callTimeout(liveCallTimeoutMs(interactiveBrowser, timeoutMs), TimeUnit.MILLISECONDS)
            .connectTimeout(timeoutMs.toLong(), TimeUnit.MILLISECONDS)
            .readTimeout(timeoutMs.toLong(), TimeUnit.MILLISECONDS)
            .writeTimeout(timeoutMs.toLong(), TimeUnit.MILLISECONDS)
    private val base by lazy {
        newBaseBuilder(budget.args.live, budget.args.interactiveBrowser, budget.timeout).build()
    }
    internal fun liveCallTimeoutMs(interactive: Boolean, timeoutMs: Int): Long = if (interactive) 0L else timeoutMs.toLong()
    private val normal by lazy { build(false) }
    private val script by lazy { build(true) }
    fun client() = if (rhinoContextOrNull == null) normal else script
    fun setup(b: Budget, fixtures: JsonObject, source: Source) {
        budget = b
        responses = fixtures.obj("responses")
        origin = runCatching { source.url.substringBefore(',').toHttpUrl().origin() }.getOrDefault("")
        fixtures.getAsJsonArray("allowedOrigins")?.forEach { item ->
            val u = item.asString.toHttpUrl()
            requireArg(u.host in listOf("127.0.0.1","::1") && u.encodedPath == "/" && u.username.isEmpty() && u.password.isEmpty())
            budget.allowed += u.origin()
        }
        URL.setURLStreamHandlerFactory { protocol ->
            if (protocol != "http" && protocol != "https") null else object: URLStreamHandler() {
                override fun getDefaultPort() = if (protocol == "https") 443 else 80
                override fun openConnection(url: URL) = JsoupConnection(url)
                override fun openConnection(url: URL, proxy: Proxy) = openConnection(url)
            }
        }
        Browser.prepare()
        System.setSecurityManager(Egress)
    }
    private fun build(js: Boolean) = base.newBuilder().addInterceptor { chain ->
        try { exchange(chain,js) } catch (s: Stop) { throw IOException(s.code,s) }
    }.build()
    private fun fixture(req: Request): Response {
        val url = req.url.toString()
        val hit = responses["${req.method} $url"] ?: responses[url] ?: Guard.abort(Stop("FIXTURE_MISS",5))
        val entry = if (hit.isJsonPrimitive) JsonObject().apply { add("body",hit) } else hit.asJsonObject
        val headers = Headers.Builder()
        for ((k,v) in entry.obj("headers").entrySet()) {
            if (v.isJsonArray) v.asJsonArray.forEach { headers.addUnsafeNonAscii(k,it.asString) }
            else headers.addUnsafeNonAscii(k,v.asString)
        }
        val mime = headers["Content-Type"]?.substringBefore(';') ?: "text/html"
        val bytes = if (entry.has("base64")) java.util.Base64.getDecoder().decode(entry.str("base64")) else entry.str("body").toByteArray()
        return Response.Builder().request(req).protocol(Protocol.HTTP_1_1).message("Fixture")
            .headers(headers.build()).code(entry.get("status")?.asInt ?: 200)
            .body(bytes.toResponseBody("$mime; charset=utf-8".toMediaTypeOrNull())).build()
    }
    private fun exchange(chain: Interceptor.Chain, js: Boolean): Response {
        var request = chain.request()
        var prior: Response? = null
        val anonymous = budget.args.anonymous
        val follow = request.tag(JsoupConnection::class.java) == null
        while (true) {
            val url = request.url
            val useCookies = !anonymous && (request.header(CookieManager.cookieJarHeader) == "1" || (url.origin() == origin && Session.hasCookies()))
            val builder = request.newBuilder().removeHeader(CookieManager.cookieJarHeader)
            // Keep live connections pooled (Keep-Alive / HTTP/2) so multi-stage requests share the verified exit IP.
            if (anonymous || url.origin() != origin) {
                for (name in request.headers.names().filter(Secrets::sensitive)) {
                    Secrets.header(name, request.header(name).orEmpty())
                    builder.removeHeader(name)
                }
            } else {
                Session.userAgent?.let { ua ->
                    val cur = request.header("User-Agent")
                    if (cur.isNullOrBlank() || cur == io.legado.app.help.config.AppConfig.userAgent) builder.header("User-Agent", ua)
                }
                Session.headers.forEach { (key,value) -> builder.header(key,value) }
            }
            val outgoing = if (useCookies) CookieManager.loadRequest(builder.build()) else builder.build()
            budget.admitBrowserFirst(outgoing, js, prior != null)?.use { lease ->
                return interactiveResponse(outgoing, prior).also { lease.record["status"] = it.code }
            }
            val lease = budget.admit(url.toString(),request.method,js,prior != null)
            var needInteractive = false
            lease.use {
                val log = it.record
                log["requestHeaders"] = Secrets.headers(outgoing.headers.toMap())
                val response = try {
                    if (budget.args.live) Egress.proceed(chain,outgoing) else fixture(outgoing)
                } catch (error: IOException) {
                    log["error"] = error.javaClass.simpleName
                    Guard.abort(Stop("NETWORK_ERROR",5))
                }
                response.use { res ->
                    log["status"] = res.code
                    log["responseHeaders"] = Secrets.headers(res.headers.toMap())
                    res.headers("Set-Cookie").forEach { value -> Secrets.header("Set-Cookie",value) }
                    val location = res.header("Location").orEmpty()
                    var restrictedCode = budget.checkRestricted(res.code,location,res.header("cf-mitigated").equals("challenge",true))
                    if (restrictedCode == null && res.isRedirect && loginLocation.containsMatchIn(location)) restrictedCode = "RESTRICTED_RESPONSE"
                    val stream = res.body.byteStream()
                    val bytes = stream.readNBytes(16 * 1024 * 1024 + 1)
                    if (bytes.size > 16 * 1024 * 1024) Guard.abort(Stop("RESPONSE_LIMIT",4))
                    val type = res.body.contentType()
                    if (restrictedCode == null && (type == null || type.type == "text" || type.subtype.contains("json") || type.subtype.contains("xml") || type.subtype.contains("javascript"))) {
                        val charset = type?.charset() ?: charset(EncodingDetect.getHtmlEncode(bytes))
                        log["charset"] = charset.name()
                        restrictedCode = budget.checkRestricted(res.code, String(bytes,charset))
                    }
                    if (restrictedCode != null) {
                        if (budget.args.interactiveBrowser && res.code != 429) {
                            needInteractive = true
                            return@use
                        }
                        Guard.abort(Stop(restrictedCode, 4))
                    }
                    if (useCookies) {
                        CookieManager.saveResponse(res)
                        Session.observe(url, res.headers)
                    }
                    val next = if (follow && res.isRedirect && location.isNotEmpty()) url.resolve(location) else null
                    val clean = res.newBuilder().priorResponse(prior)
                    if (anonymous) clean.removeHeader("Set-Cookie").removeHeader("Set-Cookie2").networkResponse(null)
                    if (next == null) return clean.body(bytes.toResponseBody(type)).build()
                    prior = clean.body(ByteArray(0).toResponseBody()).networkResponse(null).cacheResponse(null).build()
                    request = request.newBuilder().url(next).apply {
                        if (url.origin() != next.origin()) request.headers.names().forEach(::removeHeader)
                        if (res.code !in listOf(307,308) && request.method != "HEAD") {
                            get(); removeHeader("Content-Type"); removeHeader("Content-Length")
                        }
                    }.build()
                }
            }
            if (needInteractive) return interactiveResponse(outgoing, prior)
        }
    }
    private fun interactiveResponse(request: Request, prior: Response?): Response {
        val safeHeaders = linkedMapOf<String, String>()
        for (name in request.headers.names()) {
            if (!Secrets.sensitive(name) && name.lowercase() !in setOf("connection", "host", "content-length", "accept-encoding")) {
                request.header(name)?.let { safeHeaders[name] = it }
            }
        }
        val verified = Browser.interactive(request.url.toString(), "Verification", headerMap = safeHeaders)
        return verified.raw.newBuilder().priorResponse(prior)
            .body(verified.body.orEmpty().toResponseBody("text/html; charset=utf-8".toMediaTypeOrNull())).build()
    }
    // JsExtensions.get/head/post use Jsoup's URLConnection, not the app's OkHttp singleton.
    private class JsoupConnection(url: URL): HttpURLConnection(url) {
        private val buffer = ByteArrayOutputStream()
        private val response by lazy {
            val builder = Request.Builder().url(url).tag(JsoupConnection::class.java,this)
            requestProperties.forEach { (k,v) -> v.forEach { builder.addHeader(k,it) } }
            val body = if (method == "POST" || doOutput) buffer.toByteArray().toRequestBody() else null
            script.newCall(builder.method(method,body).build()).execute()
        }
        override fun getOutputStream() = buffer
        override fun connect() { if (!doOutput) responseCode = response.code }
        override fun getInputStream() = response.body.byteStream()
        override fun getResponseCode() = response.code
        override fun getResponseMessage() = response.message
        override fun getErrorStream() = if (response.code >= 400) inputStream else null
        override fun getHeaderField(name: String?) = name?.let { response.header(it) }
        override fun getHeaderFieldKey(n: Int) = if (n in 1..response.headers.size) response.headers.name(n-1) else null
        override fun getHeaderField(n: Int) = when (n) {
            0 -> "HTTP/1.1 ${response.code} ${response.message}"
            in 1..response.headers.size -> response.headers.value(n-1)
            else -> null
        }
        override fun disconnect() { response.close() }
        override fun usingProxy() = false
    }
}

private object NoProxySocketFactory : SocketFactory() {
    override fun createSocket(): Socket = Socket(Proxy.NO_PROXY)
    override fun createSocket(host: String, port: Int): Socket = connectNoProxy(InetSocketAddress(host, port))
    override fun createSocket(host: String, port: Int, localHost: InetAddress, localPort: Int): Socket =
        connectNoProxy(InetSocketAddress(host, port), InetSocketAddress(localHost, localPort))
    override fun createSocket(host: InetAddress, port: Int): Socket = connectNoProxy(InetSocketAddress(host, port))
    override fun createSocket(address: InetAddress, port: Int, localAddress: InetAddress, localPort: Int): Socket =
        connectNoProxy(InetSocketAddress(address, port), InetSocketAddress(localAddress, localPort))
    private fun connectNoProxy(target: InetSocketAddress, local: InetSocketAddress? = null): Socket {
        val socket = Socket(Proxy.NO_PROXY)
        try {
            if (local != null) socket.bind(local)
            socket.connect(target)
            return socket
        } catch (error: Throwable) {
            runCatching { socket.close() }
            throw error
        }
    }
}

// Live interactive Chromium bypasses Fetch interception, so the bridge cannot admit the navigation.
internal fun Budget.admitBrowserFirst(request: Request, js: Boolean, redirect: Boolean): Lease? =
    if (args.browserFirst(request.method)) admit(request.url.toString(), request.method, js, redirect, browser = true, interactive = true)
    else null
