package android.system

import java.io.FileDescriptor
object OsConstants { const val SEEK_SET = 0 }
object Os {
    @JvmStatic fun lseek(fd: FileDescriptor, offset: Long, whence: Int): Long = legado.unsupported("Android.fd")
    @JvmStatic fun read(fd: FileDescriptor, bytes: ByteArray, start: Int, length: Int): Int = legado.unsupported("Android.fd")
}
