package legado

import com.google.gson.*
import io.legado.app.data.entities.BookSource
import io.legado.app.model.analyzeRule.AnalyzeRule
import io.legado.app.utils.GSON
import org.mozilla.javascript.Context
import java.nio.file.Files
import java.nio.file.Path

val json = GsonBuilder().serializeNulls().disableHtmlEscaping().create()
typealias Row = MutableMap<String, Any?>
fun row(vararg pairs: Pair<String,Any?>): Row = linkedMapOf(*pairs)
fun JsonObject.str(name: String) = get(name)?.takeIf { it.isJsonPrimitive }?.asString.orEmpty()
fun JsonObject.obj(name: String) = get(name)?.takeIf { it.isJsonObject }?.asJsonObject ?: JsonObject()
fun parse(path: Path): JsonElement = try {
    Files.newBufferedReader(path).use { GsonBuilder().setStrictness(Strictness.STRICT).create().fromJson(it, JsonElement::class.java) }
        ?: throw Stop("INVALID_JSON", 3)
} catch (_: JsonParseException) { throw Stop("INVALID_JSON", 3) }
fun requireArg(ok: Boolean, code: String = "INVALID_ARGUMENT") { if (!ok) throw Stop(code, 2) }
val stages = linkedMapOf("search" to "ruleSearch", "info" to "ruleBookInfo", "toc" to "ruleToc",
    "content" to "ruleContent", "explore" to "ruleExplore")
val readerActions = mapOf(
    "auth" to setOf("login", "refresh", "status", "list", "logout"),
    "shelf" to setOf("add", "show", "list", "remove", "progress"),
    "cache" to setOf("sync", "status", "clear"),
    "read" to emptySet(), "export" to emptySet()
)
val commands = stages.keys + setOf("validate", "inspect", "run", "replay", "remote-debug") + readerActions.keys
class Options(args: Array<String>) {
    val command = args.firstOrNull()?.takeIf { it in commands } ?: "unknown"
    val reader = command in readerActions
    val action = if (readerActions[command].isNullOrEmpty()) null else args.getOrNull(1)
    val paths = ArrayList<Path>()
    private val opts = mutableMapOf<String,String>()
    operator fun get(key: String) = opts[key]
    fun has(key: String) = key in opts
    fun number(key: String, default: Int, min: Int = 0) = opts[key]?.let {
        it.toIntOrNull()?.takeIf { n -> n >= min } ?: throw Stop("INVALID_ARGUMENT",2)
    } ?: default
    val static get() = command in setOf("validate", "inspect")
    val remoteDebug get() = command == "remote-debug"
    val live get() = has("live")
    val anonymous get() = has("no-cookies")
    val interactiveBrowser get() = has("interactive-browser")
    fun browserFirst(method: String) = live && interactiveBrowser && method == "GET"
    val mode get() = when {
        static || (reader && !live && !has("fixture")) -> "offline"
        remoteDebug -> "legado-web"
        live -> "live"
        else -> "replay"
    }
    val selectors = listOf("source-index", "source-name", "source-url")
    init {
        val flags = setOf("live","allow-high-risk","pretty","json","no-cookies","skip-explore","interactive-browser","keep-saved") +
            if (reader) setOf("offline", "fetch-missing", "next", "prev") else emptySet()
        val params = selectors + listOf("query","book-url","toc-url","chapter-url","explore-url","explore-index",
            "fixture","timeout-ms","interactive-timeout-ms","min-interval-ms","max-requests","max-redirects","cred-file","session-state","only-field","break-at",
            "legado-web","ws-port") + if (reader) listOf("home", "account", "book-id", "name", "author",
                "chapter", "offset", "range", "format", "output", "max-age-sec") else emptyList()
        var i = if (action == null) 1 else 2
        while (i < args.size) {
            val arg = args[i++]
            if (!arg.startsWith("--")) { paths.add(Path.of(arg)); continue }
            val key = arg.drop(2)
            requireArg(!has(key) && (key in flags || key in params))
            opts[key] = if (key in flags) "true" else args.getOrNull(i++)?.takeUnless { it.isBlank() || it.startsWith("--") }
                ?: throw Stop("INVALID_ARGUMENT",2)
        }
        if (reader) {
            val actions = readerActions.getValue(command)
            requireArg(actions.isEmpty() || action in actions)
            requireArg(paths.size <= 1 && !has("session-state") && !has("break-at") && !has("only-field"))
            requireArg(!has("offline") || !(live || has("fixture") || has("fetch-missing")))
            requireArg(!has("fetch-missing") || command == "export" && (live || has("fixture")))
            requireArg(!interactiveBrowser || live && command == "auth" && action in setOf("login", "refresh"))
            requireArg(!anonymous || command != "auth", "ANONYMOUS_CONFLICT")
            requireArg(listOf("next", "prev", "chapter").count(::has) <= 1)
        } else requireArg(command != "unknown" && paths.isNotEmpty() && (command == "validate" || paths.size == 1))
        requireArg(selectors.count(::has) <= 1 && !(has("explore-url") && has("explore-index")))
        requireArg(!live || !(has("only-field") || has("break-at") || has("fixture")))
        if (anonymous) requireArg(!static && !remoteDebug && !has("session-state") && !has("cred-file") && !interactiveBrowser, "ANONYMOUS_CONFLICT")
        if (has("skip-explore")) requireArg(command in setOf("run","replay") && !has("explore-index") && !has("explore-url"))
        if (static) requireArg(!live && !has("session-state") && !has("cred-file") && !has("fixture") && !interactiveBrowser)
        if (command == "replay") requireArg(!live && !has("fixture"))
        if (remoteDebug) {
            requireArg(has("legado-web") && has("query"))
            requireArg(!live && !interactiveBrowser && !has("fixture") && !has("session-state") && !has("cred-file") &&
                !has("only-field") && !has("break-at") && !has("explore-url") && !has("explore-index") &&
                !has("book-url") && !has("toc-url") && !has("chapter-url"))
            if (has("ws-port")) requireArg(number("ws-port", 1, 1) <= 65535)
        } else {
            requireArg(!has("legado-web") && !has("ws-port") && !has("keep-saved"))
            if (has("interactive-timeout-ms")) requireArg(interactiveBrowser)
            if (!reader && !static && command != "replay") requireArg(live || has("fixture"), "LIVE_OPT_IN_REQUIRED")
        }
        if (command in setOf("run","search","remote-debug")) requireArg(has("query"))
        if (command in setOf("info","toc","content")) requireArg(has(mapOf("info" to "book-url", "toc" to "toc-url", "content" to "chapter-url").getValue(command)))
        number("source-index", 0); number("explore-index", 0)
    }
}

private val roots = ("bookSourceUrl bookSourceName bookSourceGroup bookSourceType bookUrlPattern customOrder enabled enabledExplore " +
    "jsLib enabledCookieJar concurrentRate header loginUrl loginUi loginCheckJs coverDecodeJs bookSourceComment variableComment " +
    "lastUpdateTime respondTime weight exploreUrl exploreScreen ruleExplore searchUrl ruleSearch ruleBookInfo ruleToc ruleContent " +
    "ruleReview eventListener customButton").split(' ')
private val interpolation = Regex("""\{\{[\s\S]*?}}""")
val jsCall = Regex("""\bjava\.([\w$]+)\s*\(""")
fun dialect(rule: String) = when {
    rule.startsWith("@css:",true) -> "css"
    rule.startsWith("@xpath:",true) || rule.startsWith('/') -> "xpath"
    rule.startsWith("@json:",true) || rule.startsWith("$.") || rule.startsWith("$[") -> "jsonpath"
    rule.startsWith(":") || rule.startsWith("##") -> "regex"
    rule.contains("@js:",true) || rule.contains("<js>",true) || rule.contains("@webjs:",true) -> "js"
    rule.contains("{{") -> "template"
    else -> "jsoup"
}
private val opPattern = Regex("&&|\\|\\||%%|##|@js:|<js>|@webjs:", RegexOption.IGNORE_CASE)
fun operators(rule: String) = opPattern.findAll(rule).map { it.value }.toList()
fun highRisk(s: String) = java.text.Normalizer.normalize(s, java.text.Normalizer.Form.NFKC).contains("esj", true)
class Source(val raw: JsonObject, val index: Int, val file: String) {
    val url = raw.str("bookSourceUrl")
    val name = raw.str("bookSourceName")
    val id get() = row("index" to index,"name" to name,"url" to url)
    val login = listOf("loginUrl","loginUi","loginCheckJs").any { raw.str(it).isNotBlank() }
    val fallback get() = raw.obj("ruleExplore").str("bookList").isBlank()
    val risky get() = highRisk(url) || highRisk(name)
    fun entity(): BookSource {
        val copy = raw.deepCopy()
        if (copy.get("header")?.isJsonObject == true) copy.addProperty("header",copy.obj("header").toString())
        if (copy.str("ruleExplore").isBlank() && copy.get("ruleExplore")?.isJsonPrimitive == true) copy.remove("ruleExplore")
        return try { GSON.fromJson(copy, BookSource::class.java) } catch (_: RuntimeException) { throw Stop("INVALID_SOURCE",3) }
    }
    fun profile(): Row {
        val errors = mutableListOf<String>()
        val warnings = mutableListOf<String>()
        val dialects = sortedSetOf<String>()
        val ops = sortedSetOf<String>()
        val calls = sortedMapOf<String,Int>()
        val all = raw.toString()
        val risks = row("requiresLogin" to login,"highRiskSite" to risky,"usesJsLib" to raw.str("jsLib").isNotBlank(),
            "usesWebView" to Regex("webview|webjs", RegexOption.IGNORE_CASE).containsMatchIn(all),"exploreFallbackToSearch" to fallback)
        for (key in listOf("bookSourceName","bookSourceUrl")) if (raw.str(key).isBlank()) errors += key
        for ((key,value) in raw.entrySet()) {
            if (key !in roots) { warnings += "UNKNOWN_FIELD"; continue }
            if (value.isJsonNull && key !in listOf("bookSourceName","bookSourceUrl","bookSourceType","enabled","enabledExplore")) continue
            val valid = when (key) {
                "enabled", "enabledExplore", "enabledCookieJar", "eventListener", "customButton" -> value.isJsonPrimitive && value.asJsonPrimitive.isBoolean
                "bookSourceType", "customOrder", "lastUpdateTime", "respondTime", "weight" -> value.isJsonPrimitive && value.asJsonPrimitive.isNumber &&
                    value.asString.toLongOrNull() != null && (key != "bookSourceType" || value.asLong in 0L..4L)
                "header" -> value.isJsonObject && value.asJsonObject.entrySet().all { it.value.isJsonPrimitive && it.value.asJsonPrimitive.isString } ||
                    value.isJsonPrimitive && value.asJsonPrimitive.isString
                in stages.values, "ruleReview" -> value.isJsonObject || key == "ruleExplore" && value.isJsonPrimitive && value.asString.isBlank()
                else -> value.isJsonPrimitive && value.asJsonPrimitive.isString
            }
            if (!valid) errors += key
        }
        if (raw.str("bookUrlPattern").isNotBlank() && runCatching { Regex(raw.str("bookUrlPattern")) }.isFailure) errors += "bookUrlPattern"
        val parser = AnalyzeRule()
        for (section in stages.values + "ruleReview") for ((field,value) in raw.obj(section).entrySet()) {
            val path = "$section.$field"
            if (value.isJsonNull) continue
            if (!value.isJsonPrimitive || !value.asJsonPrimitive.isString && field != "canReName") { errors += path; continue }
            val rule = value.asString.trim()
            if (rule.isEmpty()) continue
            dialects += dialect(rule); ops += operators(rule)
            try {
                parser.splitSourceRule(rule)
                if (rule.startsWith(":") && !rule.contains("{{")) Regex(rule.drop(1).substringBefore("&&").substringBefore("@js:"))
                if (rule.startsWith("@css:",true)) org.jsoup.Jsoup.parse("").select(rule.drop(5).substringBefore('@').substringBefore("##").substringBefore("||").substringBefore("&&"))
                if (rule.startsWith("$." ) && !rule.contains("{{")) com.jayway.jsonpath.JsonPath.compile(rule.substringBefore('@').substringBefore("##").substringBefore("||").substringBefore("&&"))
                if (rule.contains("<js>",true) && !rule.contains("</js>",true)) errors += path
                if (rule.startsWith("@js:",true)) Context.enter().use { cx ->
                    cx.languageVersion = Context.VERSION_ES6
                    // Only the syntax probe substitutes template slots; AnalyzeRule evaluates the original.
                    val script = interpolation.replace(rule.drop(4), "0")
                    cx.compileFunction(cx.initSafeStandardObjects(), "function validate(){\n$script\n}","rule",1,null)
                }
            } catch (_: Exception) { errors += path }
        }
        jsCall.findAll(all).forEach { calls.merge(it.groupValues[1],1,Int::plus) }
        if (runCatching { entity() }.isFailure) errors += "BookSource"
        return id.apply { putAll(row("file" to Path.of(file).fileName.toString(),"valid" to errors.isEmpty(),
            "errors" to errors.distinct(),"warnings" to warnings.distinct(),"risks" to risks,"fields" to roots.filter(raw::has),
            "javaCalls" to calls.keys,"javaCallCounts" to calls,"dialects" to dialects,"operators" to ops)) }
    }
}
fun expand(input: JsonElement, file: String): List<Source> {
    val items = if (input.isJsonArray) input.asJsonArray.toList() else listOf(input)
    if (items.isEmpty()) throw Stop("EMPTY_SOURCE",3)
    return items.mapIndexed { i, item -> Source(if (item.isJsonObject) item.asJsonObject else JsonObject(),i,file) }
}
