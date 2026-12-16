package legado

import com.google.gson.*
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.nio.ByteBuffer
import java.nio.channels.FileChannel
import java.nio.file.*
import java.nio.file.attribute.AclEntryType
import java.nio.file.attribute.AclFileAttributeView
import java.nio.file.attribute.PosixFilePermissions
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Semaphore
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

fun elapsed(start: Long) = (System.nanoTime() - start) / 1_000_000
fun HttpUrl.origin() = "$scheme://$host:$port"
fun String.sha256() = java.util.HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(toByteArray()))
val isWindows = System.getProperty("os.name", "").startsWith("Windows", ignoreCase = true)
val isMac = System.getProperty("os.name", "").startsWith("Mac", ignoreCase = true)
val privateMode = PosixFilePermissions.fromString("rw-------")
val privateDirMode = PosixFilePermissions.fromString("rwx------")
fun isPosixFs(path: Path) = path.fileSystem.supportedFileAttributeViews().contains("posix")
fun restrictWindowsAcl(path: Path) {
    val aclView = Files.getFileAttributeView(path, AclFileAttributeView::class.java)
    if (aclView != null) {
        runCatching {
            val owner = aclView.owner
            val kept = aclView.acl.filter { entry ->
                val who = entry.principal().name.substringAfterLast('\\').lowercase()
                entry.principal() == owner || who == "system" || who == "administrators"
            }
            if (kept.isNotEmpty()) aclView.acl = kept
        }
    } else {
        val f = path.toFile()
        f.setReadable(false, false); f.setReadable(true, true)
        f.setWritable(false, false); f.setWritable(true, true)
    }
}
fun createPrivateDir(path: Path) {
    if (isPosixFs(path)) {
        Files.createDirectories(path, PosixFilePermissions.asFileAttribute(privateDirMode))
    } else {
        Files.createDirectories(path)
        restrictWindowsAcl(path)
    }
}
fun createPrivateTempFile(dir: Path, prefix: String, suffix: String): Path {
    return if (isPosixFs(dir)) {
        Files.createTempFile(dir, prefix, suffix, PosixFilePermissions.asFileAttribute(privateMode))
    } else {
        val tmp = Files.createTempFile(dir, prefix, suffix)
        restrictWindowsAcl(tmp)
        tmp
    }
}
fun openPrivateChannel(path: Path): FileChannel {
    val opts = setOf(StandardOpenOption.CREATE, StandardOpenOption.READ, StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS)
    return if (isPosixFs(path)) {
        FileChannel.open(path, opts, PosixFilePermissions.asFileAttribute(privateMode))
    } else {
        val ch = FileChannel.open(path, opts)
        restrictWindowsAcl(path)
        ch
    }
}
fun privateFile(path: Path) {
    if (!Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)) throw Stop("PRIVATE_FILE_REQUIRED", 4)
    if (isPosixFs(path)) {
        if (Files.getPosixFilePermissions(path) != privateMode ||
            Files.getOwner(path).name != System.getProperty("user.name")) throw Stop("PRIVATE_FILE_REQUIRED", 4)
        return
    }
    val owner = runCatching { Files.getOwner(path).name.substringAfterLast('\\') }.getOrDefault("")
    val me = System.getProperty("user.name", "")
    if (owner.isNotEmpty() && !owner.equals(me, true) && !owner.equals("Administrators", true)) {
        throw Stop("PRIVATE_FILE_REQUIRED", 4)
    }
    val aclView = Files.getFileAttributeView(path, AclFileAttributeView::class.java)
    if (aclView != null) {
        val worldAllow = aclView.acl.any { entry ->
            entry.type() == AclEntryType.ALLOW && entry.principal().name.substringAfterLast('\\').equals("Everyone", true)
        }
        if (worldAllow) throw Stop("PRIVATE_FILE_REQUIRED", 4)
    }
}
private const val hidden = "[REDACTED]"
object Secrets {
    private val values = ConcurrentHashMap.newKeySet<String>()
    private val key = Regex("(?i)cookie|authorization|api[-_]?key|token|password|passwd|secret|credential|session[-_]?id|bearer|auth[-_]?key")
    private val line = Regex("""(?i)(?:set-cookie|cookie|authorization|x-api-key|\w*token|password|secret)\s*[:=]\s*[^\r\n]+""")
    fun sensitive(name: String) = key.containsMatchIn(name)
    fun add(value: String?) { if (!value.isNullOrBlank() && value != hidden) values.add(value) }
    fun header(name: String, value: String) {
        if (!sensitive(name)) return
        add(value)
        if (name.equals("Set-Cookie",true)) add(value.substringBefore(';').substringAfter('=', "").trim())
        if (name.equals("Cookie",true)) value.split(';').forEach { add(it.substringAfter('=', "").trim()) }
        if (name.contains("authorization",true)) add(value.substringAfter(' '))
    }
    fun clean(value: String): String {
        var s = value
        for (secret in values.sortedByDescending { it.length }) s = s.replace(secret, hidden)
        return line.replace(s, hidden)
    }
    fun sanitize(elem: JsonElement): JsonElement = when {
        elem.isJsonObject -> JsonObject().apply {
            elem.asJsonObject.entrySet().forEach { (k,v) ->
                val contractual = k in setOf("schemaVersion","engineBaseline","command","mode","stage","field","dialect","code","remediation","method")
                add(k, when {
                    contractual -> v
                    sensitive(k) && v.isJsonPrimitive && v.asJsonPrimitive.isString -> JsonPrimitive(hidden)
                    else -> sanitize(v)
                })
            }
        }
        elem.isJsonArray -> JsonArray().apply { elem.asJsonArray.forEach { add(sanitize(it)) } }
        elem.isJsonPrimitive && elem.asJsonPrimitive.isString -> JsonPrimitive(clean(elem.asString))
        else -> elem
    }
    fun url(raw: String): String {
        val u = raw.toHttpUrlOrNull() ?: return hidden
        return u.newBuilder().username("").password("").query(null).fragment(null).build().toString()
    }
    fun headers(map: Map<String,String>) = map.mapValues { (k,v) ->
        header(k, v)
        if (k.equals("Content-Type",true) || k.equals("Content-Length",true)) v else hidden
    }
}

// Hold the kernel lock through response inspection; OS close recovers crashed owners.
class SiteLocks(private val interval: Int, private val timeout: Int) {
    private val gates = ConcurrentHashMap<String, Semaphore>()
    private val dir by lazy {
        val parent = System.getenv("LEGADO_CLI_LOCK_DIR") ?: if (isWindows) {
            System.getenv("LOCALAPPDATA")?.takeIf { it.isNotBlank() }?.let { Path.of(it, "legado-cli", "locks").toString() }
                ?: Path.of(System.getProperty("user.home"), ".local", "state", "legado-cli", "locks").toString()
        } else "${System.getProperty("user.home")}/.local/state/legado-cli/locks"
        val path = Path.of(parent)
        createPrivateDir(path)
        if (Files.isSymbolicLink(path)) throw Stop("UNSAFE_LOCK_DIR", 4)
        if (isPosixFs(path)) {
            if (Files.getOwner(path).name != System.getProperty("user.name") ||
                Files.getPosixFilePermissions(path).any { !it.name.startsWith("OWNER_") }) throw Stop("UNSAFE_LOCK_DIR", 4)
        }
        path
    }
    fun acquire(host: String): AutoCloseable {
        val id = host.lowercase().trimEnd('.').sha256()
        val gate = gates.computeIfAbsent(id) { Semaphore(1,true) }
        val start = System.nanoTime()
        if (!gate.tryAcquire(timeout.toLong(), TimeUnit.MILLISECONDS)) throw Stop("SITE_BUSY",4)
        var file: FileChannel? = null
        try {
            val channel = openPrivateChannel(dir.resolve(id))
            file = channel
            while (channel.tryLock() == null) {
                if (elapsed(start) >= timeout) throw Stop("SITE_BUSY",4)
                Thread.sleep(20)
            }
            if (interval > 0) {
                val stamp = ByteBuffer.allocate(8)
                if (channel.read(stamp, 0) == 8) {
                    val delay = stamp.getLong(0) + interval - System.currentTimeMillis()
                    if (delay in 1..interval.toLong()) Thread.sleep(delay)
                }
                Guard.check()
                channel.write(stamp.clear().putLong(System.currentTimeMillis()).flip(), 0)
            }
            return AutoCloseable { try { channel.close() } finally { gate.release() } }
        } catch (t: Throwable) {
            file?.close(); gate.release(); throw t
        }
    }
}
val restrictedStatuses = setOf(401,403,407,429)
val loginLocation = Regex("""(?i)(?:^|/)(?:login|signin|sign-in|log-in|passport/login)(?:[./?#;]|$)""")
val passiveWaitPattern = Regex("""(?i)_cf_chl_opt|challenges\.css|cdn-cgi/challenge-platform|just a moment\s*(?:\.{3}|…)|\bno-js\b|somework(?:[.\w-]*\.js)?""")
val interactiveChallengePattern = Regex("""(?i)turnstile|challenges\.cloudflare\.com|captcha|geetest|人[机機][验驗][证證]|滑[块塊][验驗][证證]|搜[索尋][验驗][证證]|请输入图片中的验证码|请完成安全验证|verify (?:that )?you are human|search_challenge""")
// As in gate.py, mask only the 0x0 background frame URL, not the rest of the tag.
private const val frameAttrs = """(?:\s+[^\s"'<>/=]+(?:\s*=\s*(?:"[^"<>]*"|'[^'<>]*'|[^\s"'<>]+))?)*?"""
private const val zeroSize = """\s*=\s*(?:"0"|'0'|0)(?=[\s/>])"""
private val backgroundAframe = Regex(
    """(?i)(<iframe(?=$frameAttrs\s+width$zeroSize)(?=$frameAttrs\s+height$zeroSize)""" +
    """$frameAttrs\s+src\s*=\s*["']?)(?:(?:https?:)?//(?:www\.)?(?:google\.com|recaptcha\.net))?""" +
    """/recaptcha/(?:[\w.-]+/)+aframe(?=[?#"'\s>])""")
val restrictedPattern = Regex("""(?is)<title[^>]*>\s*(?:403|429|access denied|forbidden|too many requests|(?:用户|用戶|会员|會員)?(?:登录|登入|登錄)|sign in|log[ -]?in)|<input\b[^>]{0,512}\btype\s*=\s*["']?password\b|(?:请|請|必须|必須|需要|需)(?:先)?(?:登录|登入|登錄)|login required|(?:log in|sign in) to (?:continue|read|view)|error\s*(?:code)?\s*[:：]?\s*1015|^\s*(?:403 forbidden|429 too many requests|too many requests|访问过于频繁|请求过于频繁)\s*$""")
class Budget(val args: Options) {
    val max = args.number("max-requests",10,1)
    val interval = args.number("min-interval-ms",1500,500)
    val timeout = args.number("timeout-ms",15000,1)
    private val redirects = args.number("max-redirects",5)
    val counts = row("maxRequests" to max,"usedRequests" to 0,"jsNetworkCalls" to 0,"redirectHops" to 0,"minIntervalMs" to interval)
    val remaining get() = max - (counts["usedRequests"] as Int)
    val allowed = mutableSetOf<String>()
    private val locks = SiteLocks(interval,timeout)
    private fun inc(key: String) { counts[key] = (counts[key] as Int) + 1 }
    private fun reject(code: String): Nothing = Guard.abort(Stop(code,4))
    fun checkRestricted(status: Int, text: String = "", challenge: Boolean = false, allowPassive: Boolean = !args.anonymous): String? {
        val screened = if (status !in restrictedStatuses && "/aframe" in text) backgroundAframe.replace(text, "\$1") else text
        if (challenge || interactiveChallengePattern.containsMatchIn(screened)) return "CHALLENGE_REQUIRED"
        if (status in restrictedStatuses || restrictedPattern.containsMatchIn(text)) return "RESTRICTED_RESPONSE"
        if (!allowPassive && passiveWaitPattern.containsMatchIn(text)) return "CHALLENGE_REQUIRED"
        return null
    }
    fun screen(status: Int, text: String = "", challenge: Boolean = false, allowPassive: Boolean = !args.anonymous) {
        checkRestricted(status, text, challenge, allowPassive)?.let { reject(it) }
    }
    fun admit(raw: String, method: String, js: Boolean, redirect: Boolean, browser: Boolean = false, interactive: Boolean = false): Lease {
        Guard.check()
        val url = raw.toHttpUrlOrNull() ?: reject("OFFLINE_BLOCKED")
        if (url.username.isNotEmpty() || url.password.isNotEmpty()) reject("CREDENTIAL_IN_URL")
        if (browser && !args.live && url.origin() !in allowed) reject("OFFLINE_BLOCKED")
        if (args.live && !args.has("allow-high-risk") && highRisk(url.host)) reject("HIGH_RISK")
        if (!interactive && (interactiveChallengePattern.containsMatchIn(raw) || (args.anonymous && passiveWaitPattern.containsMatchIn(raw)))) reject("CHALLENGE_REQUIRED")
        synchronized(this) {
            if (remaining <= 0) reject("BUDGET_EXCEEDED")
            if (redirect && counts["redirectHops"] as Int >= redirects) reject("REDIRECT_LIMIT")
        }
        val lock = if (args.live && !interactive) locks.acquire(url.host) else null
        try {
            synchronized(this) {
                Guard.check()
                if (remaining <= 0) reject("BUDGET_EXCEEDED")
                if (redirect && counts["redirectHops"] as Int >= redirects) reject("REDIRECT_LIMIT")
                inc("usedRequests"); if (redirect) inc("redirectHops"); if (js) inc("jsNetworkCalls")
                val record = row("url" to Secrets.url(raw),"method" to method,"status" to 0,"charset" to "UTF-8",
                    "requestHeaders" to emptyMap<String,String>(),"responseHeaders" to emptyMap<String,String>(),
                    "startMs" to System.currentTimeMillis(),"elapsedMs" to 0,"js" to js,"redirect" to redirect,"webView" to browser)
                Hooks.current?.requests?.add(record)
                return Lease(record,lock)
            }
        } catch (t: Throwable) { lock?.close(); throw t }
    }
}
class Lease(val record: Row, private val lock: AutoCloseable?): AutoCloseable {
    private val start = System.nanoTime()
    private val closed = AtomicBoolean()
    override fun close() {
        if (closed.compareAndSet(false,true)) {
            record["elapsedMs"] = elapsed(start)
            lock?.close()
        }
    }
}
