package androidx.room

import kotlin.reflect.KClass

annotation class ColumnInfo(val name: String = "", val defaultValue: String = "")
annotation class PrimaryKey(val autoGenerate: Boolean = false)
annotation class Entity(val tableName: String, val indices: Array<Index> = [],
                       val primaryKeys: Array<String> = [], val foreignKeys: Array<ForeignKey> = [])
annotation class Index(vararg val value: String, val unique: Boolean = false)
annotation class ForeignKey(val entity: KClass<*>, val parentColumns: Array<String>,
                            val childColumns: Array<String>, val onDelete: Int) {
    companion object { const val CASCADE = 5 }
}
annotation class Ignore
annotation class TypeConverter
annotation class TypeConverters(vararg val value: KClass<*>)
annotation class DatabaseView(val value: String, val viewName: String)
