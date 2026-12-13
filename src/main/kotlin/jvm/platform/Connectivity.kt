package android.net

class Uri(val value: String) {
    companion object { fun fromFile(file: java.io.File) = Uri(file.toURI().toString()) }
    override fun toString() = value
}
class ConnectivityManager {
    companion object { const val TYPE_WIFI = 1; const val TYPE_MOBILE = 0; const val TYPE_ETHERNET = 9; const val TYPE_VPN = 17 }
    class Info(val type: Int, val isConnected: Boolean)
    val activeNetworkInfo: Info? get() = legado.unsupported("Android.ConnectivityManager")
    val activeNetwork: Any? get() = legado.unsupported("Android.ConnectivityManager")
    fun getNetworkCapabilities(network: Any): NetworkCapabilities? = legado.unsupported("Android.ConnectivityManager")
}
class NetworkCapabilities {
    companion object { const val TRANSPORT_WIFI = 1; const val TRANSPORT_CELLULAR = 0; const val TRANSPORT_ETHERNET = 3; const val TRANSPORT_VPN = 4 }
    fun hasTransport(type: Int): Boolean = legado.unsupported("Android.NetworkCapabilities")
}
