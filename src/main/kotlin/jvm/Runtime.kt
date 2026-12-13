package legado

class Stop(val code: String, val exit: Int, val capability: String? = null) : RuntimeException(code)

object Guard {
    @Volatile var failure: Stop? = null
    @Synchronized fun abort(error: Stop): Nothing {
        if (failure == null) failure = error
        throw failure!!
    }
    fun check() { failure?.let { throw it } }
}
fun unsupported(name: String): Nothing = Guard.abort(Stop("UNSUPPORTED_CAPABILITY", 6, name))
