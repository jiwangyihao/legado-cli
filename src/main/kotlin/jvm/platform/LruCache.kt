package androidx.collection

open class LruCache<K, V: Any>(private val limit: Int) {
    private val entries = LinkedHashMap<K,V>(16, 0.75f, true)
    private var size = 0
    protected open fun sizeOf(key: K, value: V) = 1
    @Synchronized operator fun get(key: K) = entries[key]
    @Synchronized fun remove(key: K) = entries.remove(key)?.also { size -= sizeOf(key, it) }
    @Synchronized fun snapshot() = LinkedHashMap(entries)
    @Synchronized fun put(key: K, value: V): V? {
        val old = remove(key)
        entries[key] = value
        size += sizeOf(key, value)
        while (size > limit) remove(entries.keys.first())
        return old
    }
}
