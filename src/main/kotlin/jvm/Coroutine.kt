package io.legado.app.help.coroutine

import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlin.coroutines.CoroutineContext

class Coroutine<T>(val deferred: Deferred<T>, val executeContext: CoroutineContext) {
    companion object {
        fun <T> async(scope: CoroutineScope, context: CoroutineContext, start: CoroutineStart = CoroutineStart.DEFAULT,
                      executeContext: CoroutineContext = Dispatchers.Default, semaphore: Semaphore? = null,
                      block: suspend () -> T) = Coroutine(scope.async(context, start) {
            if (semaphore == null) block() else semaphore.withPermit { block() }
        }, executeContext)
    }
}
