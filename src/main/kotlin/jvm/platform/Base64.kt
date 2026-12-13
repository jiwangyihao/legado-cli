package android.util

object Base64 {
    const val DEFAULT = 0
    const val NO_WRAP = 2
    fun decode(data: String, flags: Int): ByteArray {
        val codec = if (flags and 8 != 0) java.util.Base64.getUrlDecoder() else java.util.Base64.getDecoder()
        return codec.decode(data.filterNot(Char::isWhitespace))
    }
    fun encodeToString(data: ByteArray, flags: Int): String {
        val codec = if (flags and 8 != 0) java.util.Base64.getUrlEncoder() else java.util.Base64.getEncoder()
        val s = (if (flags and 1 != 0) codec.withoutPadding() else codec).encodeToString(data)
        val newline = if (flags and 4 != 0) "\r\n" else "\n"
        return if (flags and NO_WRAP != 0 || s.isEmpty()) s else s.chunked(76).joinToString(newline, postfix = newline)
    }
}
