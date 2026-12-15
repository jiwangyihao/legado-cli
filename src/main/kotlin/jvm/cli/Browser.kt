package legado

import com.google.gson.JsonObject
import com.sun.net.httpserver.HttpExchange
import com.sun.net.httpserver.HttpServer
import io.legado.app.help.http.BackstageWebView
import io.legado.app.help.http.StrResponse
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.net.InetSocketAddress
import java.nio.file.Files
import java.nio.file.Path
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.*

private class Admission(private val budget: Budget, private val js: Boolean, private val interactive: Boolean = false, private val deferChallenge: Boolean = false) : AutoCloseable {
    private val token = UUID.randomUUID().toString() + UUID.randomUUID()
    private val server = HttpServer.create(InetSocketAddress("127.0.0.1",0),4)
    private val pool = Executors.newFixedThreadPool(4)
    private val leases = ConcurrentHashMap<String,Lease>()
    val config = row("admissionToken" to token,"admissionUrl" to "http://127.0.0.1:${server.address.port}/admit",
        "remainingRequests" to budget.remaining,"minIntervalMs" to budget.interval)
    init {
        server.executor = pool
        server.createContext("/admit") { exchange -> exchange.use { call(it) } }
        server.start()
    }
    private fun call(x: HttpExchange) {
        val auth = x.requestHeaders.getFirst("Authorization").orEmpty()
        if (x.requestMethod != "POST" || x.requestURI.path != "/admit" ||
            !MessageDigest.isEqual(auth.toByteArray(),"Bearer $token".toByteArray())) {
            x.sendResponseHeaders(403,-1); return
        }
        val answer = try {
            val msg = json.fromJson(String(x.requestBody.readNBytes(65536)),JsonObject::class.java)
            when (msg.str("op")) {
                "admit" -> {
                    val id = UUID.randomUUID().toString()
                    val url = msg.str("url")
                    val uri = url.toHttpUrlOrNull() ?: throw Stop("OFFLINE_BLOCKED",4)
                    if (uri.host == "127.0.0.1" && uri.port == server.address.port) throw Stop("OFFLINE_BLOCKED",4)
                    leases[id] = budget.admit(url,msg.str("method"),js,msg["redirect"].asBoolean,true,interactive)
                    row("ok" to true,"allowed" to true,"requestId" to id,"remainingRequests" to budget.remaining)
                }
                "release" -> {
                    val lease = leases.remove(msg.str("requestId")) ?: throw Stop("ERROR",5)
                    lease.use {
                        val status = msg["status"].asInt
                        it.record["status"] = status
                        if (interactive) {
                            if (status == 429) Guard.abort(Stop("RESTRICTED_RESPONSE",4))
                        } else if (!deferChallenge || status == 429) {
                            if (msg.str("reason") == "RESTRICTED_RESPONSE") Guard.abort(Stop("RESTRICTED_RESPONSE",4))
                            budget.screen(status,challenge = msg["challenge"].asBoolean && status !in restrictedStatuses)
                        }
                    }
                    row("ok" to true)
                }
                else -> throw Stop("ERROR",5)
            }
        } catch (error: Exception) {
            row("ok" to false,"allowed" to false,"status" to ((error as? Stop)?.code ?: "ERROR"))
        }
        val body = json.toJson(answer).toByteArray()
        x.responseHeaders.set("Content-Type","application/json")
        x.sendResponseHeaders(if (answer["ok"] == true) 200 else 403,body.size.toLong())
        x.responseBody.write(body)
    }
    override fun close() {
        server.stop(0); pool.shutdownNow(); pool.awaitTermination(2,TimeUnit.SECONDS)
        leases.values.forEach { it.close() }
    }
}
object Browser {
    private val home = System.getProperty("legado.home", ".")
    val executable = Path.of(home, "webview-bridge/bin/legado-webview-bridge").toAbsolutePath()
    private val bridgeScript = Path.of(home, "webview-bridge/src/bridge.py").toAbsolutePath()
    private val windowsBridgeCmd = Path.of(home, "webview-bridge/bin/legado-webview-bridge.cmd").toAbsolutePath()
    private fun probePython(cand: Path): Boolean {
        if (!Files.isRegularFile(cand)) return false
        val args = if (cand.fileName.toString().equals("py.exe", true)) listOf(cand.toString(), "-3", "--version")
            else listOf(cand.toString(), "--version")
        return runCatching {
            val proc = ProcessBuilder(args).redirectErrorStream(true).start()
            val out = proc.inputStream.use { String(it.readNBytes(512)) }
            proc.waitFor(3, TimeUnit.SECONDS) && proc.exitValue() == 0 && out.contains("Python 3", ignoreCase = true)
        }.getOrDefault(false)
    }
    private val windowsPython: Path? by lazy {
        if (!isWindows) return@lazy null
        val envPy = System.getenv("LEGADO_PYTHON")?.trim()?.trim('"').orEmpty()
        if (envPy.isNotEmpty()) {
            val p = Path.of(envPy).toAbsolutePath()
            if (Files.isRegularFile(p)) return@lazy p
        }
        val pathEnv = System.getenv("PATH")?.split(java.io.File.pathSeparatorChar).orEmpty()
        val normalDirs = pathEnv.filter { it.isNotBlank() && !it.contains("WindowsApps", ignoreCase = true) }
        val fallbackDirs = pathEnv.filter { it.isNotBlank() && it.contains("WindowsApps", ignoreCase = true) }
        for (dirs in listOf(normalDirs, fallbackDirs)) {
            for (name in listOf("python.exe", "python3.exe", "py.exe")) {
                for (dir in dirs) {
                    val cand = runCatching { Path.of(dir.trim('"'), name).toAbsolutePath() }.getOrNull() ?: continue
                    if (probePython(cand)) return@lazy cand
                }
            }
        }
        null
    }
    fun prepare() { if (isWindows) windowsPython }
    fun isAllowedExec(cmd: String): Boolean {
        if (!isWindows) return cmd == executable.toString()
        val py = windowsPython?.toString()
        return (py != null && cmd.equals(py, ignoreCase = true)) || cmd.equals(windowsBridgeCmd.toString(), ignoreCase = true)
    }
    private fun bridgeCommand(): List<String> {
        if (!isWindows) {
            if (!Files.isExecutable(executable)) unsupported("webView")
            return listOf(executable.toString())
        }
        if (!Files.isRegularFile(bridgeScript)) unsupported("webView")
        val py = windowsPython
        if (py != null) {
            val args = if (py.fileName.toString().equals("py.exe", true)) listOf(py.toString(), "-3", "-EsB", bridgeScript.toString())
                else listOf(py.toString(), "-EsB", bridgeScript.toString())
            return args
        }
        if (Files.isRegularFile(windowsBridgeCmd)) return listOf(windowsBridgeCmd.toString())
        unsupported("webView")
    }
    private val budget get() = Transport.budget
    private val ua by lazy { call(row("op" to "getWebViewUA"),budget.timeout).str("effectiveUserAgent").ifBlank { unsupported("getWebViewUA") } }
    fun userAgent() = ua
    private fun x11SocketExists(display: String): Boolean {
        val trimmed = display.trim()
        if (!trimmed.startsWith(":")) return false
        val num = trimmed.drop(1).substringBefore('.')
        return num.isNotEmpty() && num.all(Char::isDigit) && Files.exists(Path.of("/tmp/.X11-unix/X$num"))
    }
    fun hasDesktopDisplay(): Boolean {
        if (System.getenv("LEGADO_TEST_NO_DESKTOP") == "1") return false
        if (isWindows || isMac) return true
        val wayland = System.getenv("WAYLAND_DISPLAY")?.trim().orEmpty()
        if (wayland.isNotEmpty()) {
            val sock = if (wayland.startsWith("/")) Path.of(wayland) else {
                val xdg = System.getenv("XDG_RUNTIME_DIR")?.trim().orEmpty()
                if (xdg.isEmpty()) null else Path.of(xdg, wayland)
            }
            if (sock != null && Files.exists(sock)) return true
        }
        val display = System.getenv("DISPLAY")?.trim().orEmpty()
        if (display.isNotEmpty() && x11SocketExists(display)) return true
        val testDisplay = System.getenv("LEGADO_TEST_DESKTOP_DISPLAY")?.trim().orEmpty()
        if (testDisplay.isNotEmpty() && x11SocketExists(testDisplay)) return true
        return false
    }
    private fun emitEvent(event: String, fields: Map<String, Any?> = emptyMap()) {
        val payload = linkedMapOf<String, Any?>("ts" to System.currentTimeMillis(), "source" to "cli", "event" to event)
        payload.putAll(fields)
        val line = json.toJson(Secrets.sanitize(json.toJsonTree(payload))) + "\n"
        runCatching {
            System.err.print(line)
            System.err.flush()
        }
        val logPath = System.getenv("LEGADO_EVENT_LOG")?.trim().orEmpty()
        if (logPath.isNotEmpty()) {
            runCatching {
                val p = Path.of(logPath).toAbsolutePath()
                p.parent?.let { Files.createDirectories(it) }
                if (isPosixFs(p) && !Files.exists(p, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
                    Files.createFile(p, java.nio.file.attribute.PosixFilePermissions.asFileAttribute(privateMode))
                }
                Files.writeString(p, line, java.nio.charset.StandardCharsets.UTF_8,
                    java.nio.file.StandardOpenOption.CREATE, java.nio.file.StandardOpenOption.APPEND)
            }
        }
    }
    private fun interactiveTimeoutMs(): Int {
        if (budget.args.has("interactive-timeout-ms")) return budget.args.number("interactive-timeout-ms", 0, 0)
        val envVal = System.getenv("LEGADO_INTERACTIVE_TIMEOUT_MS")?.trim()?.toIntOrNull()
        if (envVal != null && envVal > 0) return envVal
        return 0
    }
    private fun invokeBridge(request: Row, timeout: Int, inheritStderr: Boolean = false): JsonObject {
        Guard.check()
        val cmd = bridgeCommand()
        val process = ProcessBuilder(cmd).apply {
            environment().keys.removeIf { it.startsWith("LEGADO_CLI_CRED_") }
            redirectError(if (inheritStderr) ProcessBuilder.Redirect.INHERIT else ProcessBuilder.Redirect.DISCARD)
        }.start()
        val read = CompletableFuture.supplyAsync { process.inputStream.use { it.readNBytes(32*1024*1024) } }
        try {
            process.outputStream.bufferedWriter().use { json.toJson(request,it) }
            if (timeout <= 0) {
                process.waitFor()
            } else if (!process.waitFor(timeout.toLong()+6000,TimeUnit.MILLISECONDS)) {
                Guard.abort(Stop("TIMEOUT",5))
            }
            val reply = json.fromJson(String(read.get(2,TimeUnit.SECONDS)),JsonObject::class.java) ?: unsupported("webView")
            Guard.check()
            return reply
        } finally {
            if (process.isAlive) {
                process.destroy()
                if (!process.waitFor(3,TimeUnit.SECONDS)) {
                    process.descendants().forEach { it.destroyForcibly() }
                    process.destroyForcibly().waitFor()
                }
            }
        }
    }
    private fun failReply(reply: JsonObject): Nothing {
        val status = reply.str("status")
        when (status) {
            "CHALLENGE_REQUIRED","RESTRICTED_RESPONSE","BUDGET_EXCEEDED","OFFLINE_BLOCKED" -> Guard.abort(Stop(status,4))
            "TIMEOUT" -> Guard.abort(Stop(status,5))
            "NO_DESKTOP_DISPLAY","BROWSER_SANDBOX_REQUIRED" -> Guard.abort(Stop(status,6))
            else -> Guard.abort(Stop("WEBVIEW_ERROR",5))
        }
    }
    private fun call(request: Row, timeout: Int, inheritStderr: Boolean = false): JsonObject {
        val reply = invokeBridge(request, timeout, inheritStderr)
        if (reply["ok"]?.asBoolean != true) failReply(reply)
        return reply
    }
    private fun prepareHeaders(url: String, headerMap: Map<String, String>?): MutableMap<String, String> {
        val headers = headerMap.orEmpty().toMutableMap()
        headers.remove("CookieJar")
        headers.entries.removeIf { it.key.equals("User-Agent",true) && (it.value.isBlank() || it.value == io.legado.app.help.config.AppConfig.userAgent) }
        if (url.toHttpUrlOrNull()?.origin() == Transport.origin) {
            Session.userAgent?.let { ua -> if (headers.keys.none { it.equals("User-Agent", true) }) headers["User-Agent"] = ua }
            headers.putAll(Session.headers)
        }
        headers.forEach(Secrets::header)
        return headers
    }
    fun interactive(
        url: String,
        title: String = "",
        html: String? = null,
        script: String? = null,
        headerMap: Map<String, String>? = null,
        delayTime: Long = 0,
        sourceRegex: String? = null,
        overrideUrlRegex: String? = null
    ): StrResponse {
        if (budget.args.anonymous) Guard.abort(Stop("ANONYMOUS_WEBVIEW_BLOCKED",4))
        if (!budget.args.interactiveBrowser) unsupported("interactiveVerification")
        if (!hasDesktopDisplay()) Guard.abort(Stop("NO_DESKTOP_DISPLAY",6))
        val targetUrl = url.takeIf { it.isNotBlank() } ?: "about:blank"
        val timeout = interactiveTimeoutMs()
        val headers = prepareHeaders(targetUrl, headerMap)
        val js = com.script.rhino.rhinoContextOrNull != null
        val res = Admission(budget, js, interactive = true).use { admission ->
            call(row("op" to "load","url" to targetUrl,"baseUrl" to targetUrl,"html" to html,"javaScript" to script,
                "headers" to headers,"cookies" to Session.outgoing(targetUrl),"sourceRegex" to sourceRegex.orEmpty(),
                "overrideUrlRegex" to overrideUrlRegex.orEmpty(),"delayTimeMs" to delayTime,"timeoutMs" to timeout,
                "encoding" to "UTF-8","budget" to admission.config,"allowedOrigins" to budget.allowed,
                "mode" to if (budget.args.live) "live" else "offline","interactive" to true,"title" to title),timeout,inheritStderr = true)
        }
        val finalUrl = res.str("finalUrl").ifBlank { targetUrl }
        res.getAsJsonArray("cookies")?.let { Session.sync(finalUrl,it.map { c -> c.asJsonObject }) }
        Session.updateUserAgent(res.str("effectiveUserAgent"))
        val (cookieCount, hasCf) = Session.cookieSummary()
        val savedOk = runCatching { Session.save(); true }.getOrElse {
            emitEvent("session_save_warning", row("errorType" to it.javaClass.simpleName))
            false
        }
        emitEvent("session_saved", row("saved" to (savedOk && Session.hasPath()), "cookieCount" to cookieCount, "hasCfClearance" to hasCf))
        val diag = res.obj("diagnostics")
        Hooks.current?.web?.add(row("headless" to diag.get("headless"),"interactive" to true,"admittedRequests" to diag.get("admittedRequests"),
            "redirectHops" to diag.get("redirectHops"),"cookieCount" to res.getAsJsonArray("cookies")?.size()))
        val body = when {
            !sourceRegex.isNullOrEmpty() -> res.str("matchedSourceUrl")
            !overrideUrlRegex.isNullOrEmpty() -> res.str("matchedOverrideUrl")
            !script.isNullOrBlank() -> res.str("jsResult")
            else -> res.str("body")
        }
        return StrResponse(finalUrl,body)
    }
    fun load(view: BackstageWebView): StrResponse {
        if (budget.args.anonymous) Guard.abort(Stop("ANONYMOUS_WEBVIEW_BLOCKED",4))
        val url = view.url?.takeIf { it.isNotBlank() } ?: view.tag ?: "about:blank"
        val timeout = minOf(view.timeout,budget.timeout.toLong()).toInt()
        val headers = prepareHeaders(url, view.headerMap)
        val script = if (view.isRule && view.result != null) "window.result=${json.toJson(view.result)};\n${view.javaScript}" else view.javaScript
        val js = com.script.rhino.rhinoContextOrNull != null
        val defer = budget.args.interactiveBrowser
        val res = Admission(budget,js,deferChallenge = defer).use { admission ->
            invokeBridge(row("op" to "load","url" to url,"baseUrl" to url,"html" to view.html,"javaScript" to script,
                "headers" to headers,"cookies" to Session.outgoing(url),"sourceRegex" to view.sourceRegex.orEmpty(),
                "overrideUrlRegex" to view.overrideUrlRegex.orEmpty(),"delayTimeMs" to view.delayTime,"timeoutMs" to timeout,
                "encoding" to "UTF-8","budget" to admission.config,"allowedOrigins" to budget.allowed,
                "mode" to if (budget.args.live) "live" else "offline"),timeout)
        }
        if (res["ok"]?.asBoolean != true) {
            val status = res.str("status")
            val httpStatus = res.get("httpStatus")?.takeIf { it.isJsonPrimitive }?.asInt
            if (defer && (status == "CHALLENGE_REQUIRED" || status == "RESTRICTED_RESPONSE") && httpStatus != 429) {
                return interactive(url, "Verification", view.html, script, view.headerMap, view.delayTime, view.sourceRegex, view.overrideUrlRegex)
            }
            failReply(res)
        }
        val finalUrl = res.str("finalUrl").ifBlank { url }
        res.getAsJsonArray("cookies")?.let { Session.sync(finalUrl,it.map { c -> c.asJsonObject }) }
        Session.updateUserAgent(res.str("effectiveUserAgent"))
        val diag = res.obj("diagnostics")
        Hooks.current?.web?.add(row("headless" to diag.get("headless"),"admittedRequests" to diag.get("admittedRequests"),
            "redirectHops" to diag.get("redirectHops"),"cookieCount" to res.getAsJsonArray("cookies")?.size()))
        val body = when {
            !view.sourceRegex.isNullOrEmpty() -> res.str("matchedSourceUrl")
            !view.overrideUrlRegex.isNullOrEmpty() -> res.str("matchedOverrideUrl")
            !script.isNullOrBlank() -> res.str("jsResult")
            else -> res.str("body")
        }
        return StrResponse(finalUrl,body)
    }
}
