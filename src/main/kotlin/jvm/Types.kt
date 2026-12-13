package io.legado.app.help.book

import io.legado.app.constant.BookType
import io.legado.app.data.entities.Book

fun Book.removeAllBookType() { type = type and BookType.allBookType.inv() }
fun Book.addType(value: Int) { type = type or value }
