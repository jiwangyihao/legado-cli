package legado

import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.jupiter.api.Assertions.*
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import java.nio.file.Files
import java.nio.file.Path

class ReaderCliTest {
    @TempDir lateinit var dir: Path
    private val home get() = dir.resolve("home")
    private val probe = "examples/probe.json"
    private val secret = "fixture-private-marker"

    private fun cli(vararg args: String, error: String? = null): JsonObject {
        val process = ProcessBuilder(Path.of(System.getProperty("java.home"), "bin", "java").toString(),
            "-Djava.security.manager=allow", "-javaagent:" + System.getProperty("reader.jar"),
            "-cp", System.getProperty("reader.classpath"), "legado.MainKt", *args)
        process.environment().apply {
            keys.removeIf { it.startsWith("LEGADO_CLI_CRED_") }
            put("LEGADO_CLI_HOME", home.toString())
        }
        val p = process.redirectError(ProcessBuilder.Redirect.INHERIT).start()
        val text = p.inputStream.bufferedReader().use { it.readText() }
        assertFalse(text.contains(secret))
        assertFalse(text.contains(dir.toString()))
        val report = JsonParser.parseString(text).asJsonObject
        assertEquals(report["exitCode"].asInt, p.waitFor())
        assertEquals(error == null, report["ok"].asBoolean, text)
        if (error != null) assertEquals(error, report["diagnostics"].asJsonArray[0].asJsonObject.str("code"), text)
        return report.obj("data")
    }

    @Test fun privateProfilesAndLegacyReplay() {
        val cred = createPrivateTempFile(dir, "cred", ".json")
        Files.writeString(cred, """{"headers":{"Authorization":"Bearer $secret","Cookie":"sid=$secret"}}""")
        for (action in listOf("login", "refresh")) {
            cli("auth", action, probe, "--account", "a", "--cred-file", cred.toString(), "--pretty")
        }
        fun status(label: String) = cli("auth", "status", probe, "--account", label).obj("profile").str("status")
        assertEquals("active", status("a"))
        val store = legado.reader.LibraryStore(home)
        assertTrue(store.withProfileState("https://library.invalid/", "a") { state ->
            assertTrue(state.obj("profileHeaders").str("Authorization") == "Bearer $secret")
        })
        cli("auth", "login", probe, "--cred-file", cred.toString(), "--no-cookies", error = "ANONYMOUS_CONFLICT")
        assertEquals("missing", status("b"))
        assertEquals(1, cli("auth", "list")["profiles"].asJsonArray.size())
        val id = cli("shelf", "add", probe, "--book-url", "/book").str("bookId")
        cli("cache", "sync", "--book-id", id, "--account", "a", "--fixture", probe)
        assertFalse(Files.readString(home.resolve("library.json")).contains(secret))
        cli("auth", "logout", probe, "--account", "a")
        assertEquals("missing", status("a"))
        assertTrue(cli("replay", probe, "--no-cookies", "--json").obj("content").str("text").contains("river"))
    }

    @Test fun incrementalSyncResumeAndExport() {
        val fixture = parse(Path.of(probe)).asJsonObject
        val responses = fixture.obj("responses")
        val url = "https://library.invalid/"
        responses.addProperty(url + "chapters", responses.str(url + "chapters") +
            "<a class='chapter' href='/read/2'>Downstream</a>")
        responses.addProperty(url + "read/2", "<article>Second chapter.</article>")
        val file = dir.resolve("fixture.json")
        Files.writeString(file, fixture.toString())
        val id = cli("shelf", "add", file.toString(), "--home", home.toString(), "--book-url", "/book").str("bookId")
        assertEquals("$url|${url}book".sha256().take(16), id)
        val key = arrayOf("--book-id", id)
        val replay = arrayOf("--fixture", file.toString())
        cli("cache", "sync", *key, *replay, "--range", "1")
        cli("read", *key, "--offline", "--chapter", "2", error = "CHAPTER_NOT_CACHED")
        val output = dir.resolve("book.md")
        val export = arrayOf("export", *key, "--format", "md", "--output", output.toString())
        assertEquals("[2]", cli(*export, "--offline")["missingChapters"].toString())
        assertEquals("[]", cli(*export, *replay, "--fetch-missing")["missingChapters"].toString())
        assertTrue(Files.readString(output).contains("Second chapter"))
        cli("cache", "sync", *key, *replay, "--max-requests", "2")
        cli("read", *key, "--chapter", "1", "--offline")
        cli("read", *key, "--next", "--offline", "--offset", "3")
        assertEquals(3, cli("read", *key, "--offline").obj("progress")["offset"].asInt)
        assertEquals(1, cli("read", *key, "--prev", "--offline")["chapterNumber"].asInt)
        cli("cache", "clear", *key)
        cli("cache", "sync", *key, *replay, "--max-requests", "2", error = "BUDGET_EXCEEDED")
        responses.addProperty(url + "read/1", "<article>login required</article>")
        Files.writeString(file, fixture.toString())
        cli("cache", "sync", *key, *replay, error = "RESTRICTED_RESPONSE")
        responses.addProperty(url + "read/1", "<article>captcha</article>")
        Files.writeString(file, fixture.toString())
        cli("cache", "sync", *key, *replay, error = "CHALLENGE_REQUIRED")
        cli("read", *key, "--offline", *replay, error = "INVALID_ARGUMENT")
        cli("shelf", "remove", *key)
        assertEquals(0, cli("shelf", "list")["books"].asJsonArray.size())
    }

    @Test fun installDistLaunchersInjectJvmOptionsAndReplay() {
        val installDir = Path.of(System.getProperty("reader.installDist"))
        val unixScript = installDir.resolve("bin/legado-cli")
        val winScript = installDir.resolve("bin/legado-cli.bat")
        val unixText = Files.readString(unixScript)
        val winText = Files.readString(winScript)
        assertTrue(unixText.contains("-Dlegado.home=\"\$APP_HOME\""))
        assertTrue(unixText.contains("-Djava.security.manager=allow"))
        assertTrue(unixText.contains("-Xmx512m"))
        assertTrue(unixText.contains("-javaagent:\"\$APP_HOME/lib/legado-cli.jar\""))
        assertTrue(winText.contains("-Djava.net.useSystemProxies=true"))
        assertTrue(winText.contains("-Dfile.encoding=UTF-8"))
        assertTrue(winText.contains("-Dstdout.encoding=UTF-8"))
        assertTrue(winText.contains("-Dstderr.encoding=UTF-8"))
        assertTrue(winText.contains("-Dlegado.home=\"%APP_HOME%\""))
        assertTrue(winText.contains("-Djava.security.manager=allow"))
        assertTrue(winText.contains("-Xmx512m"))
        assertTrue(winText.contains("-javaagent:\"%APP_HOME%\\lib\\legado-cli.jar\""))
        val isWindows = System.getProperty("os.name").lowercase().contains("win")
        val launcher = if (isWindows) listOf("cmd", "/c", winScript.toString()) else listOf(unixScript.toString())
        fun runLauncher(vararg args: String): Pair<Int, String> {
            val pb = ProcessBuilder(launcher + args)
            pb.environment().apply {
                keys.removeIf { it.startsWith("LEGADO_CLI_CRED_") }
                put("JAVA_HOME", System.getProperty("java.home"))
                put("LEGADO_CLI_HOME", home.toString())
            }
            val p = pb.redirectError(ProcessBuilder.Redirect.INHERIT).start()
            val out = p.inputStream.bufferedReader().use { it.readText() }
            return p.waitFor() to out
        }
        val (verCode, verOut) = runLauncher("--version")
        assertEquals(0, verCode, verOut)
        assertTrue(verOut.trim().startsWith("legado-cli "), verOut)
        val (replayCode, replayOut) = runLauncher("replay", probe, "--skip-explore")
        assertEquals(0, replayCode, replayOut)
        val report = JsonParser.parseString(replayOut).asJsonObject
        assertTrue(report["ok"].asBoolean, replayOut)
        assertFalse(replayOut.contains("UnsupportedOperationException"), replayOut)
    }
}
