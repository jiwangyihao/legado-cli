package android.text

object TextUtils {
    fun isEmpty(s: CharSequence?) = s.isNullOrEmpty()
    fun join(separator: CharSequence, items: Iterable<*>) = items.joinToString(separator)
    fun join(separator: CharSequence, items: Array<*>) = items.joinToString(separator)
}
class Editable private constructor(private val value: String) : CharSequence by value {
    object Factory {
        fun getInstance() = this
        fun newEditable(s: String) = Editable(s)
    }
}
