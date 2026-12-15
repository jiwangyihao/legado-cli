package legado

import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import okhttp3.*
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException
import java.net.Proxy
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.Path
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

private data class ReturnEnvelope(val isSuccess: Boolean, val errorMsg: String, val data: JsonElement?)

object RemoteWeb {
    private val jsonMedia = "application/json; charset=utf-8".toMediaType()
    private val tsPrefix = Regex("""^\[\d{2}:\d{2}\.\d{3}\]\s*""")
    private val countPattern = Regex("""(?:◇书籍总数|◇目录总数|└列表大小)\s*[:：]\s*(\d+)""")
    private val stackErrorPattern = Regex("""(?:Exception|Error)\b|\bat\s+[\w$.]+\(""")

    private fun parseEnvelope(raw: String): ReturnEnvelope? {
        val trimmed = raw.trim()
        if (!trimmed.startsWith("{")) return null
        val obj = runCatching { JsonParser.parseString(trimmed) }.getOrNull()
            ?.takeIf { it.isJsonObject }?.asJsonObject ?: return null
        val successElem = obj.get("isSuccess")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isBoolean } ?: return null
        return ReturnEnvelope(successElem.asBoolean, obj.str("errorMsg"), obj.get("data"))
    }

    private fun scrubSourceSecrets(raw: JsonObject) {
        val headerElem = raw.get("header") ?: return
        val headerObj = when {
            headerElem.isJsonObject -> headerElem.asJsonObject
            headerElem.isJsonPrimitive && headerElem.asJsonPrimitive.isString -> {
                val s = headerElem.asString.trim()
                if (s.startsWith("{")) runCatching { JsonParser.parseString(s) }.getOrNull()?.takeIf { it.isJsonObject }?.asJsonObject else null
            }
            else -> null
        } ?: return
        for ((k, v) in headerObj.entrySet()) {
            if (v.isJsonPrimitive && v.asJsonPrimitive.isString) Secrets.header(k, v.asString)
        }
    }

    private fun wireSourceJson(raw: JsonObject): JsonObject {
        val copy = raw.deepCopy()
        if (copy.get("header")?.isJsonObject == true) {
            copy.addProperty("header", copy.obj("header").toString())
        }
        if (copy.str("ruleExplore").isBlank() && copy.get("ruleExplore")?.isJsonPrimitive == true) {
            copy.remove("ruleExplore")
        }
        return copy
    }

    private fun httpGet(client: OkHttpClient, url: String): Pair<Int, String> {
        val req = Request.Builder().url(url).get().header("Connection", "close").build()
        client.newCall(req).execute().use { res ->
            return res.code to res.body.string()
        }
    }

    private fun httpPostJson(client: OkHttpClient, url: String, payload: String): Pair<Int, String> {
        val req = Request.Builder().url(url).post(payload.toRequestBody(jsonMedia)).header("Connection", "close").build()
        client.newCall(req).execute().use { res ->
            return res.code to res.body.string()
        }
    }

    private fun requiredStages(query: String): List<String> = when {
        query.startsWith("http://", true) || query.startsWith("https://", true) -> listOf("info", "toc", "content")
        query.contains("::") -> listOf("explore", "info", "toc", "content")
        query.startsWith("++") -> listOf("toc", "content")
        query.startsWith("--") -> listOf("content")
        else -> listOf("search", "info", "toc", "content")
    }

    private fun parseDebugLogs(query: String, rawLogs: List<String>, executed: MutableList<Row>): Pair<Boolean, Row> {
        val required = requiredStages(query)
        var currentStage: String? = null
        var expectField: String? = null

        var searchDone = false
        var exploreDone = false
        var infoDone = false
        var infoSkipped = false
        var tocDone = false
        var contentDone = false
        var searchCount: Int? = null
        var chapterCount: Int? = null
        var bookName = ""
        var author = ""
        var chapterTitle = ""
        var contentText = ""
        var fatalError: String? = null

        val stageFailed = linkedSetOf<String>()

        for (frame in rawLogs) {
            val msg = tsPrefix.replaceFirst(frame, "").trimEnd()
            if (msg.isBlank()) {
                expectField = null
                continue
            }
            if (expectField != null && msg.startsWith("└")) {
                val value = msg.removePrefix("└").trimStart('\n', '\r')
                when (expectField) {
                    "bookName" -> if (value.isNotBlank() && bookName.isBlank()) bookName = value.trim()
                    "author" -> if (value.isNotBlank() && author.isBlank()) author = value.trim()
                    "chapterTitle" -> if (value.isNotBlank()) chapterTitle = value.trim()
                    "content" -> if (value.isNotBlank()) contentText = value.trim()
                }
                expectField = null
                continue
            }
            expectField = null

            when {
                msg.contains("︾开始解析搜索页") -> currentStage = "search"
                msg.contains("︾开始解析发现页") -> currentStage = "explore"
                msg.contains("︾开始解析详情页") -> currentStage = "info"
                msg.contains("≡已获取目录链接,跳过详情页") -> {
                    currentStage = "info"
                    infoDone = true
                    infoSkipped = true
                }
                msg.contains("︾开始解析目录页") -> currentStage = "toc"
                msg.contains("︾开始解析正文页") -> currentStage = "content"

                msg.contains("︽搜索页解析完成") -> searchDone = true
                msg.contains("︽发现页解析完成") -> exploreDone = true
                msg.contains("︽详情页解析完成") -> infoDone = true
                msg.contains("︽目录页解析完成") -> tocDone = true
                msg.contains("︽正文页解析完成") -> contentDone = true

                msg.contains("┌获取书名") -> expectField = "bookName"
                msg.contains("┌获取作者") -> expectField = "author"
                msg.contains("┌获取章节名称") -> expectField = "chapterTitle"
                msg.contains("┌获取正文内容") -> expectField = "content"

                msg.contains("︽未获取到书籍") -> {
                    fatalError = "NO_BOOK"
                    stageFailed += (currentStage ?: required.first())
                }
                msg.contains("≡没有正文章节") -> {
                    fatalError = "TOC_EMPTY"
                    stageFailed += "toc"
                }
                msg.contains("数据必须为Json格式") || msg.contains("不能为空") || msg.contains("cannot_empty", true) -> {
                    fatalError = "PROTOCOL_ERROR"
                    stageFailed += (currentStage ?: required.first())
                }
                msg.contains("内容为空") || msg.contains("ContentEmptyException") -> {
                    fatalError = "CONTENT_EMPTY"
                    stageFailed += "content"
                }
                msg.contains("TocEmptyException") -> {
                    fatalError = "TOC_EMPTY"
                    stageFailed += "toc"
                }
                else -> {
                    countPattern.find(msg)?.groupValues?.get(1)?.toIntOrNull()?.let { n ->
                        when (currentStage) {
                            "search", "explore" -> searchCount = n
                            "toc" -> chapterCount = n
                        }
                    }
                    if (stackErrorPattern.containsMatchIn(msg)) {
                        fatalError = fatalError ?: "DEBUG_EXCEPTION"
                        currentStage?.let { stageFailed += it }
                    }
                }
            }
        }

        val stageOkMap = linkedMapOf<String, Boolean>()
        for (stage in required) {
            val ok = when (stage) {
                "search" -> searchDone && "search" !in stageFailed && (searchCount == null || searchCount > 0)
                "explore" -> exploreDone && "explore" !in stageFailed && (searchCount == null || searchCount > 0)
                "info" -> infoDone && "info" !in stageFailed
                "toc" -> tocDone && "toc" !in stageFailed && (chapterCount == null || chapterCount > 0)
                "content" -> contentDone && "content" !in stageFailed && contentText.isNotBlank()
                else -> false
            }
            stageOkMap[stage] = ok
            val rec = row("stage" to stage, "ok" to ok)
            when (stage) {
                "search", "explore" -> {
                    rec["count"] = searchCount
                    if (bookName.isNotBlank()) rec["bookName"] = Secrets.clean(bookName)
                }
                "info" -> {
                    rec["skipped"] = infoSkipped
                    if (bookName.isNotBlank()) rec["bookName"] = Secrets.clean(bookName)
                    if (author.isNotBlank()) rec["author"] = Secrets.clean(author)
                }
                "toc" -> rec["chapterCount"] = chapterCount
                "content" -> {
                    if (chapterTitle.isNotBlank()) rec["chapterTitle"] = Secrets.clean(chapterTitle)
                    rec["contentLength"] = contentText.length
                }
            }
            executed += rec
        }

        val allOk = rawLogs.isNotEmpty() && fatalError == null && stageOkMap.values.all { it }
        val summary = row(
            "query" to query,
            "requiredStages" to required,
            "bookName" to Secrets.clean(bookName),
            "author" to Secrets.clean(author),
            "searchCount" to searchCount,
            "chapterCount" to chapterCount,
            "chapterTitle" to Secrets.clean(chapterTitle),
            "contentLength" to contentText.length,
            "contentPreview" to Secrets.clean(contentText).take(160),
            "error" to fatalError
        )
        return allOk to summary
    }

    fun debug(opts: Options, src: Source, data: Row, executed: MutableList<Row>) {
        val rawWeb = opts["legado-web"]!!.trim().trimEnd('/')
        val baseUrl = rawWeb.toHttpUrlOrNull() ?: throw Stop("INVALID_ARGUMENT", 2)
        if (baseUrl.scheme !in listOf("http", "https")) throw Stop("INVALID_ARGUMENT", 2)
        if (baseUrl.username.isNotEmpty() || baseUrl.password.isNotEmpty()) throw Stop("CREDENTIAL_IN_URL", 4)
        val wsPort = opts.number("ws-port", baseUrl.port + 1, 1)
        if (wsPort > 65535) throw Stop("INVALID_ARGUMENT", 2)
        val timeoutMs = opts.number("timeout-ms", 30_000, 1)
        val keepSaved = opts.has("keep-saved")
        val query = opts["query"]!!
        requireArg(query.isNotBlank())

        val httpBase = "${baseUrl.scheme}://${baseUrl.host}:${baseUrl.port}"
        val wsScheme = if (baseUrl.scheme == "https") "wss" else "ws"
        val wsUrl = "$wsScheme://${baseUrl.host}:$wsPort/bookSourceDebug"
        data["legadoWeb"] = row("httpUrl" to httpBase, "wsUrl" to wsUrl)

        scrubSourceSecrets(src.raw)
        val candidateWire = wireSourceJson(src.raw)

        val client = OkHttpClient.Builder()
            .proxy(Proxy.NO_PROXY)
            .followRedirects(false)
            .followSslRedirects(false)
            .retryOnConnectionFailure(false)
            .connectTimeout(timeoutMs.toLong(), TimeUnit.MILLISECONDS)
            .readTimeout(timeoutMs.toLong(), TimeUnit.MILLISECONDS)
            .writeTimeout(timeoutMs.toLong(), TimeUnit.MILLISECONDS)
            .callTimeout(timeoutMs.toLong(), TimeUnit.MILLISECONDS)
            .build()
        val wsClient = client.newBuilder().callTimeout(0, TimeUnit.MILLISECONDS).readTimeout(0, TimeUnit.MILLISECONDS).build()

        // Serialize debug calls against the same Legado App WebSocket (Debug.callback is a global singleton).
        val serialLock = SiteLocks(0, timeoutMs)
        var backupPath: Path? = null
        var backupJson: JsonObject? = null
        var existedBefore = false
        var savedCandidate = false
        var rollbackFailed = false
        val rollbackRecord = row("attempted" to false, "action" to "none", "ok" to true, "existedBefore" to false)

        try {
            // 1. Probe /getBookSources (leniently parse NanoHTTPD text/html ReturnData JSON; empty list still means online).
            val (probeCode, probeBody) = try {
                httpGet(client, "$httpBase/getBookSources")
            } catch (_: IOException) {
                data["probe"] = row("online" to false)
                throw Stop("LEGADO_WEB_UNREACHABLE", 5)
            }
            val probeEnv = parseEnvelope(probeBody) ?: run {
                data["probe"] = row("online" to false, "httpStatus" to probeCode)
                throw Stop("LEGADO_WEB_UNREACHABLE", 5)
            }
            val sourceCount = if (probeEnv.data != null && probeEnv.data.isJsonArray) probeEnv.data.asJsonArray.size() else 0
            data["probe"] = row("online" to true, "httpStatus" to probeCode, "isSuccess" to probeEnv.isSuccess, "sourceCount" to sourceCount)

            serialLock.acquire("legado-web:${baseUrl.host}:$wsPort").use {
                // 2. Backup existing source before overwriting.
                val encodedUrl = URLEncoder.encode(src.url, StandardCharsets.UTF_8)
                val (_, getBody) = try {
                    httpGet(client, "$httpBase/getBookSource?url=$encodedUrl")
                } catch (_: IOException) {
                    throw Stop("LEGADO_WEB_UNREACHABLE", 5)
                }
                val getEnv = parseEnvelope(getBody) ?: throw Stop("LEGADO_WEB_INVALID_RESPONSE", 5)
                if (getEnv.isSuccess && getEnv.data != null && getEnv.data.isJsonObject) {
                    existedBefore = true
                    backupJson = getEnv.data.asJsonObject
                    scrubSourceSecrets(backupJson!!)
                    val tmpDir = Path.of(System.getProperty("java.io.tmpdir"))
                    val tmp = createPrivateTempFile(tmpDir, "legado-web-backup-", ".json")
                    Files.writeString(tmp, json.toJson(backupJson), StandardCharsets.UTF_8)
                    backupPath = tmp
                }
                rollbackRecord["existedBefore"] = existedBefore

                // 3. Save candidate source via POST /saveBookSource.
                val (_, saveBody) = try {
                    httpPostJson(client, "$httpBase/saveBookSource", json.toJson(candidateWire))
                } catch (_: IOException) {
                    throw Stop("LEGADO_WEB_UNREACHABLE", 5)
                }
                val saveEnv = parseEnvelope(saveBody)
                if (saveEnv == null || !saveEnv.isSuccess) {
                    data["backup"] = row("existedBefore" to existedBefore, "savedCandidate" to false, "keepSaved" to keepSaved)
                    throw Stop("LEGADO_WEB_SAVE_FAILED", 5)
                }
                savedCandidate = true
                data["backup"] = row("existedBefore" to existedBefore, "savedCandidate" to true, "keepSaved" to keepSaved)

                // 4. Serial WebSocket debug stream with client-side timeout.
                val logs = CopyOnWriteArrayList<String>()
                val done = CountDownLatch(1)
                val closeCode = AtomicInteger(-1)
                val closeReason = AtomicReference("")
                val wsFailure = AtomicReference<Throwable?>(null)
                val wsPayload = json.toJson(row("tag" to src.url, "key" to query))
                val wsReq = Request.Builder().url(wsUrl).build()
                val socket = wsClient.newWebSocket(wsReq, object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        webSocket.send(wsPayload)
                    }
                    override fun onMessage(webSocket: WebSocket, text: String) {
                        logs += text
                    }
                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        closeCode.set(code)
                        closeReason.set(reason)
                        webSocket.close(code, reason)
                    }
                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                        closeCode.set(code)
                        closeReason.set(reason)
                        done.countDown()
                    }
                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                        wsFailure.compareAndSet(null, t)
                        done.countDown()
                    }
                })

                val finished = done.await(timeoutMs.toLong(), TimeUnit.MILLISECONDS)
                if (!finished) {
                    socket.cancel()
                    data["ws"] = row("closeCode" to null, "closeReason" to "timeout", "frameCount" to logs.size)
                    data["logs"] = logs.map { Secrets.clean(it).take(512) }
                    throw Stop("TIMEOUT", 5)
                }
                wsFailure.get()?.let {
                    data["ws"] = row("closeCode" to closeCode.get().takeIf { c -> c >= 0 }, "closeReason" to it.javaClass.simpleName, "frameCount" to logs.size)
                    data["logs"] = logs.map { Secrets.clean(it).take(512) }
                    throw Stop("LEGADO_WEB_WS_FAILED", 5)
                }

                data["ws"] = row("closeCode" to closeCode.get(), "closeReason" to Secrets.clean(closeReason.get()), "frameCount" to logs.size)
                data["logs"] = logs.map { Secrets.clean(it).take(512) }

                // 5. Strict four-stage evaluation (never trust WS close code 1000 alone).
                val (ok, summary) = parseDebugLogs(query, logs, executed)
                data["summary"] = summary
                if (!ok) throw Stop("REMOTE_DEBUG_FAILED", 5)
            }
        } finally {
            if (savedCandidate) {
                if (keepSaved) {
                    rollbackRecord["action"] = "kept"
                    rollbackRecord["attempted"] = false
                    rollbackRecord["ok"] = true
                } else {
                    rollbackRecord["attempted"] = true
                    rollbackRecord["action"] = if (existedBefore) "restore" else "delete"
                    val restoredOk = runCatching {
                        if (existedBefore && backupPath != null) {
                            val payload = Files.readString(backupPath, StandardCharsets.UTF_8)
                            val (_, body) = httpPostJson(client, "$httpBase/saveBookSource", payload)
                            parseEnvelope(body)?.isSuccess == true
                        } else {
                            val payload = json.toJson(listOf(candidateWire))
                            val (_, body) = httpPostJson(client, "$httpBase/deleteBookSources", payload)
                            parseEnvelope(body)?.isSuccess == true
                        }
                    }.getOrDefault(false)
                    rollbackRecord["ok"] = restoredOk
                    if (!restoredOk) rollbackFailed = true
                }
            }
            data["rollback"] = rollbackRecord
            backupPath?.let { p ->
                if (!rollbackFailed) runCatching { Files.deleteIfExists(p) }
            }
            client.dispatcher.executorService.shutdown()
            client.connectionPool.evictAll()
        }
        if (rollbackFailed) throw Stop("LEGADO_WEB_ROLLBACK_FAILED", 5)
    }
}
