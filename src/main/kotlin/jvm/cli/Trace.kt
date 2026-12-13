package legado

import io.legado.app.model.analyzeRule.AnalyzeUrl
import java.util.IdentityHashMap
import java.util.concurrent.CopyOnWriteArrayList

class Stage(val name: String, val group: String, val src: Source) {
    val steps = arrayListOf<Row>()
    val requests = CopyOnWriteArrayList<Row>()
    val web = arrayListOf<Row>()
    val record = row("stage" to name,"steps" to steps,"requests" to requests,"webView" to web,"ok" to false)
    val fields = IdentityHashMap<Any,String>()
    val rules = src.raw.obj(group)
    val started = System.nanoTime()
    var field = "request"
    var extracting = false
    var failedField: String? = null
    fun rule(key: String) = if (key.contains('.')) rules.str(key.substringAfter('.')) else src.raw.str(key)
    fun find(arg: Any): String? {
        fields[arg]?.let { return it }
        if (arg !is String || arg.isEmpty()) return null
        return rules.keySet().firstOrNull { rules.str(it).removePrefix("-").removePrefix("+") == arg }?.let { "$group.$it" }
    }
}
private data class Call(val field: String, val split: Boolean, val start: Long = System.nanoTime())
object Hooks {
    @Volatile var current: Stage? = null
    lateinit var options: Options
    var breakpoint: Row? = null
    val completed = linkedSetOf<String>()
    val pending = linkedSetOf<String>()
    private var number = 0
    fun group(name: String, src: Source) = if (name == "explore" && src.fallback) "ruleSearch" else stages.getValue(name)
    fun plan(names: List<String>, src: Source, opts: Options) {
        options = opts
        for (name in names) {
            val group = group(name,src)
            if (name in listOf("search","explore")) pending += "$name.${name}Url"
            for ((field,value) in src.raw.obj(group).entrySet()) if (value.isJsonPrimitive && value.asString.isNotBlank()) pending += "$name.$group.$field"
        }
    }
    @JvmStatic fun field(getter: String, value: String?) {
        val stage = current ?: return
        if (value.isNullOrEmpty()) return
        val key = getter.removePrefix("get").replaceFirstChar(Char::lowercase)
        if (stage.rules.has(key)) stage.fields[value] = "${stage.group}.$key"
    }
    @JvmStatic fun url(rule: String, url: Any) {
        val stage = current ?: return
        if (stage.name !in listOf("search","explore") || stage.requests.isNotEmpty() || stage.extracting || stage.steps.isNotEmpty()) return
        record(stage,"${stage.name}Url",Secrets.url((url as AnalyzeUrl).url),stage.started,null)
    }
    @JvmStatic fun enter(method: String, arg: Any?): Any? {
        val stage = current ?: return null
        Guard.check()
        if (arg == null) return null
        val key = stage.find(arg) ?: return null
        if (method == "splitSourceRule") return Call(key,true)
        if (stage.extracting) return null
        stage.extracting = true
        stage.field = key
        return Call(key,false)
    }
    @JvmStatic fun exit(call: Any?, result: Any?, thrown: Throwable?) {
        val stage = current ?: return
        if (call !is Call) return
        if (call.split && thrown == null) {
            if (result is List<*> && result.isNotEmpty()) stage.fields[result] = call.field
            return
        }
        stage.extracting = false
        record(stage,call.field,result,call.start,thrown)
    }
    private fun record(s: Stage, field: String, result: Any?, start: Long, thrown: Throwable?) {
        val id = ++number
        s.field = field
        val rule = s.rule(field)
        val ops = operators(rule)
        val count = when (result) { null, "" -> 0; is Collection<*> -> result.size; else -> 1 }
        val sample = if (result is Collection<*>) result.firstOrNull() else result
        val preview = when (sample) {
            null -> ""
            is String -> when {
                sample.contains("@js:",true) || sample.contains("function(") -> "[script]"
                sample.contains('<') -> Secrets.clean(org.jsoup.Jsoup.parseBodyFragment(sample).text()).take(96)
                else -> Secrets.clean(sample).take(96)
            }
            is Number, is Boolean -> sample.toString()
            else -> "[element]"
        }
        val fail = Guard.failure
        val error = if (thrown == null && fail == null) null else row("code" to (fail?.code ?: "RULE_ERROR"),
            "message" to (thrown?.javaClass?.simpleName ?: "Request blocked"), "operatorIndex" to
                (if (thrown?.javaClass?.name?.contains("Script") == true) ops.indexOfFirst { it.contains("js",true) }.coerceAtLeast(0) else 0),
            "hint" to "Check $field against the current response")
        if (error != null && s.failedField == null) s.failedField = field
        val dialect = if (field in listOf("searchUrl","exploreUrl") && dialect(rule) != "js") "template" else dialect(rule)
        val item = row("step" to id,"field" to field,"dialect" to dialect,"operatorChain" to ops,
            "matchCount" to count,"preview" to preview,"durationMs" to elapsed(start),"ok" to (error == null),"error" to error)
        pending.remove("${s.name}.$field")
        val keys = listOf(field, "${s.name}.${field.substringAfterLast('.')}", "${s.name}.$field", "step$id")
        if (!options.has("only-field") || options["only-field"] in keys) s.steps += item
        if (error == null && options["break-at"] in keys) {
            val snapshot = row("baseUrl" to (s.requests.lastOrNull()?.get("url") ?: Secrets.url(s.src.url)),"page" to 1,
                "book" to bookData(Session.book),"chapter" to chapterData(Session.chapter),"preview" to preview,"matchCount" to count,
                "dialect" to dialect,"budget" to Transport.budget.counts.toMap(),"completedStages" to completed.toList())
            breakpoint = row("stage" to s.name,"field" to field,"step" to id,"snapshot" to snapshot,"remainingSteps" to pending.toList())
            Guard.abort(Stop("PAUSED",0))
        }
        if (thrown != null && fail == null && rule.contains("Packages.")) unsupported("Packages")
    }
}
