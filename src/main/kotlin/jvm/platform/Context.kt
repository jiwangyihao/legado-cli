package android.content

class Context {
    val cacheDir by lazy {
        java.nio.file.Files.createTempDirectory("legado-").toFile().also { dir ->
            Runtime.getRuntime().addShutdownHook(Thread { dir.deleteRecursively() })
        }
    }
    fun getString(template: String, vararg values: Any?) = template.format(*values)
}
