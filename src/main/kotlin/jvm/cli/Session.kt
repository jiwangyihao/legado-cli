package legado

import com.google.gson.JsonObject
import io.legado.app.data.appDb
import io.legado.app.data.entities.*
import io.legado.app.help.CacheManager
import io.legado.app.help.http.CookieManager
import io.legado.app.help.http.CookieStore
import io.legado.app.utils.NetworkUtils
import okhttp3.Cookie as WireCookie
import okhttp3.Headers
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.nio.file.*

object Session {
    val headers = linkedMapOf<String,String>()
    private var path: Path? = null
    private var store = JsonObject()
    private lateinit var key: String
    private val cookies = linkedMapOf<String,JsonObject>()
    private val domains = linkedSetOf<String>()
    var userAgent: String? = null
    var book = Book()
    var chapter = BookChapter()
    private val profileHeaders = JsonObject()
    fun open(args: Options, source: BookSource, profile: JsonObject? = null) {
        if (args.anonymous) {
            source.enabledCookieJar = false
            stripInlineHeaders(source, reject = false)
            return
        }
        key = "${args.mode}:${source.bookSourceUrl}".sha256()
        path = args["session-state"]?.let { Path.of(it).toAbsolutePath() }
        path?.let { p ->
            if (Files.exists(p,LinkOption.NOFOLLOW_LINKS)) {
                privateFile(p)
                store = parse(p).asJsonObject
            }
        }
        val state = profile ?: store.obj(key)
        state.obj("profileHeaders").entrySet().forEach { (name, value) ->
            profileHeaders.add(name, value)
            headers[name] = value.asString
        }
        state.get("book")?.asJsonObject?.let { b ->
            book = Book(bookUrl=b.str("bookUrl"),tocUrl=b.str("tocUrl"),origin=source.bookSourceUrl,
                originName=source.bookSourceName,name=b.str("name"),author=b.str("author"),kind=b.str("kind"),
                intro=b.str("intro"),coverUrl=b.str("coverUrl"),latestChapterTitle=b.str("lastChapter"),
                wordCount=b.str("wordCount"),variable=b.str("variable"),type=b["type"].asInt)
        }
        state.get("chapter")?.asJsonObject?.let { c ->
            chapter = BookChapter(bookUrl=book.bookUrl,url=c.str("url"),baseUrl=c.str("baseUrl"),title=c.str("title"),
                variable=c.str("variable"),index=c["index"].asInt,isVolume=c["isVolume"].asBoolean,
                isVip=c["isVip"].asBoolean,isPay=c["isPay"].asBoolean)
        }
        state.obj("cache").entrySet().forEach { (k,v) ->
            val cache = json.fromJson(v,Cache::class.java)
            if (cache.deadline == 0L || cache.deadline > System.currentTimeMillis()) {
                appDb.cacheDao.insert(cache)
                if (k.startsWith("loginHeader_")) json.fromJson(cache.value,JsonObject::class.java).entrySet().forEach { (name,h) -> Secrets.header(name,h.asString) }
            }
        }
        userAgent = state.str("userAgent").takeIf { it.isNotBlank() }
        state.obj("cookies").entrySet().forEach { (_,value) -> remember(value.asJsonObject) }
        state.obj("jar").entrySet().forEach { (domain,v) ->
            domains += domain
            Secrets.header("Cookie",v.asString)
            CookieStore.setCookie(domain,v.asString)
        }
        val info = linkedMapOf<String,String>()
        args["cred-file"]?.let {
            val file = Path.of(it).toAbsolutePath()
            requireArg(file.normalize() != path?.normalize())
            privateFile(file)
            val auth = parse(file).asJsonObject
            auth.obj("headers").entrySet().forEach { (k,v) ->
                headers[k] = v.asString
                if (args.command == "auth") profileHeaders.add(k, v)
            }
            auth.obj("loginInfo").entrySet().forEach { (k,v) -> info[k] = v.asString }
        }
        for ((name,value) in System.getenv()) if (!args.reader && name.startsWith("LEGADO_CLI_CRED_")) {
            val k = name.removePrefix("LEGADO_CLI_CRED_").lowercase()
            if (k in listOf("cookie","authorization","x_api_key","token")) headers[k.replace('_','-')] = value else info[k] = value
        }
        headers.forEach { (name,v) -> Secrets.add(v); Secrets.header(name,v) }
        injected.addAll(headers.values.filter(String::isNotBlank))
        injected.addAll(info.values.filter(String::isNotBlank))
        info.values.forEach(Secrets::add)
        if (info.isNotEmpty() && !source.putLoginInfo(json.toJson(info))) throw Stop("LOGIN_INFO",5)
        stripInlineHeaders(source, reject = args.live)
        domains += NetworkUtils.getSubDomain(source.bookSourceUrl)
    }
    private fun stripInlineHeaders(source: BookSource, reject: Boolean) {
        if (source.header?.trimStart()?.startsWith("{") == true) {
            // Keep the app's own lenient header parsing (and its invalid-header behavior).
            val headers = source.getHeaderMap(false)
            val inline = headers.keys.filter(Secrets::sensitive)
            for (name in inline) {
                val value = headers.remove(name).orEmpty()
                Secrets.header(name,value)
                if (reject && value.isNotBlank()) throw Stop("INLINE_CREDENTIALS",4)
            }
            if (inline.isNotEmpty()) source.header = json.toJson(headers)
        }
    }
    private val injected = mutableSetOf<String>()
    private fun withoutCredentials(value: com.google.gson.JsonElement): com.google.gson.JsonElement {
        if (injected.isEmpty()) return value
        return when {
            value.isJsonObject -> JsonObject().apply {
                value.asJsonObject.entrySet().forEach { (k,v) ->
                    if (injected.none(k::contains)) add(k,withoutCredentials(v))
                }
            }
            value.isJsonArray -> com.google.gson.JsonArray().apply { value.asJsonArray.forEach { add(withoutCredentials(it)) } }
            value.isJsonPrimitive && value.asJsonPrimitive.isString -> com.google.gson.JsonPrimitive(
                injected.fold(value.asString) { text, secret -> text.replace(secret,"[REDACTED]") })
            else -> value
        }
    }
    private fun remember(c: JsonObject) {
        val domain = c.str("domain").trimStart('.').lowercase()
        val path = c.str("path").ifBlank { "/" }
        val id = listOf(domain, path, c.str("name")).joinToString("\n")
        Secrets.add(c.str("value"))
        val expires = c.get("expires")?.asDouble ?: -1.0
        if (expires >= 0 && expires * 1000 <= System.currentTimeMillis()) cookies.remove(id) else cookies[id] = c
    }
    fun observe(url: HttpUrl, headers: Headers) {
        domains += NetworkUtils.getSubDomain(url.toString())
        for (c in WireCookie.parseAll(url,headers)) remember(json.toJsonTree(row("domain" to c.domain,"path" to c.path,
            "name" to c.name,"value" to c.value,"secure" to c.secure,"httpOnly" to c.httpOnly,
            "expires" to if (c.persistent) c.expiresAt / 1000 else -1)).asJsonObject)
    }
    fun outgoing(raw: String): List<JsonObject> {
        val u = raw.toHttpUrlOrNull() ?: return emptyList()
        val result = cookies.values.filter { c ->
            val d = c.str("domain").trimStart('.')
            (u.host == d || u.host.endsWith(".$d")) && (c.get("expires").asDouble < 0 || c.get("expires").asDouble * 1000 > System.currentTimeMillis())
        }.toMutableList()
        CookieStore.cookieToMap(CookieStore.getCookie(raw)).forEach { (name,v) ->
            if (result.none { it.str("name") == name }) {
                Secrets.add(v)
                result += json.toJsonTree(row("domain" to u.host,"name" to name,"value" to v,"path" to "/","httpOnly" to false,"secure" to false)).asJsonObject
            }
        }
        return result
    }
    fun sync(raw: String, list: List<JsonObject>) {
        val host = raw.toHttpUrlOrNull()?.host?.lowercase() ?: return
        val domain = NetworkUtils.getSubDomain(raw)
        domains += domain
        cookies.entries.removeIf {
            val d = it.value.str("domain").trimStart('.').lowercase()
            host == d || host.endsWith(".$d")
        }
        val nowSec = System.currentTimeMillis() / 1000.0
        val matching = list.withIndex().filter { (_, c) ->
            val d = c.str("domain").trimStart('.').lowercase()
            d.isNotEmpty() && (host == d || host.endsWith(".$d"))
        }.sortedWith(compareBy<IndexedValue<JsonObject>>(
            { if (it.value.str("value").isNotBlank()) 1 else 0 },
            { val e = it.value.get("expires")?.asDouble ?: -1.0; if (e > 0 && e <= nowSec) 0 else 1 },
            { val e = it.value.get("expires")?.asDouble ?: -1.0; if (e > 0) e else 0.0 },
            { it.index }
        ))
        val jar = linkedMapOf<String,String>()
        matching.forEach { (_, c) ->
            val e = c.get("expires")?.asDouble ?: -1.0
            remember(c)
            if (e <= 0 || e > nowSec) jar[c.str("name")] = c.str("value")
        }
        CacheManager.deleteMemory("${domain}_session_cookie")
        CookieStore.setCookie(raw,CookieStore.mapToCookie(jar))
    }
    fun updateUserAgent(ua: String?) {
        if (!ua.isNullOrBlank()) userAgent = ua
    }
    fun hasCookies(): Boolean = cookies.isNotEmpty() || domains.any { CookieStore.getCookie(it).isNotBlank() }
    fun hasPath(): Boolean = path != null
    fun cookieSummary(): Pair<Int, Boolean> {
        val hasCf = cookies.values.any { it.str("name") == "cf_clearance" && it.str("value").isNotBlank() } ||
            domains.any { CookieStore.cookieToMap(CookieStore.getCookie(it))["cf_clearance"]?.isNotBlank() == true }
        return cookies.size to hasCf
    }
    fun profileState(): JsonObject {
        val state = json.toJsonTree(row("jar" to domains.associateWith { CookieStore.getCookie(it) },
            "cookies" to cookies, "userAgent" to userAgent,
            "cache" to appDb.cacheDao.entries.filterKeys { !it.startsWith("userInfo_") })).asJsonObject
        state.add("profileHeaders", profileHeaders)
        return state
    }
    fun save() {
        val p = path ?: return
        val jar = domains.associateWith { CookieStore.getCookie(it) }
        val cache = appDb.cacheDao.entries.filterKeys { !it.startsWith("userInfo_") }
        val bookState = bookData(book).apply {
            put("variable",json.toJson(book.variableMap)); put("type",book.type)
        }
        val chapterState = chapterData(chapter).apply {
            put("variable",json.toJson(chapter.variableMap)); put("url",chapter.url); put("baseUrl",chapter.baseUrl)
        }
        val state = row("jar" to jar,"cookies" to cookies,"userAgent" to userAgent,"cache" to cache,"book" to bookState,"chapter" to chapterState)
        store.add(key,withoutCredentials(json.toJsonTree(state)))
        val parent = p.parent ?: Path.of(".").toAbsolutePath()
        Files.createDirectories(parent)
        val tmp = createPrivateTempFile(parent, ".legado-", ".tmp")
        try {
            Files.newBufferedWriter(tmp).use { json.toJson(store,it) }
            try {
                Files.move(tmp,p,StandardCopyOption.REPLACE_EXISTING,StandardCopyOption.ATOMIC_MOVE)
            } catch (_: AtomicMoveNotSupportedException) {
                Files.move(tmp,p,StandardCopyOption.REPLACE_EXISTING)
            }
        } finally { Files.deleteIfExists(tmp) }
    }
}
