package io.github.project_minigraf.minigraf

import java.math.BigInteger
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull
import kotlin.test.assertTrue
import org.junit.jupiter.api.Test

class VersionTest {
    private val numbers = "(query [:find ?n :where [?e :n ?n]])"

    private fun error(text: String, call: () -> Unit) {
        val error = assertFailsWith<MiniGrafException> { call() }
        assertTrue(error.message!!.contains(text), error.message)
    }

    private fun drain(cursor: MiniGrafCursor) = generateSequence { cursor.nextBatch(1) }.count()

    @Test
    fun versionsOfReadsAndCommits() {
        MiniGrafDb.openInMemory().use { db ->
            db.query(numbers).use { empty ->
                assertEquals(0uL, empty.snapshotVersion())
                assertEquals(0, drain(empty))
                assertEquals(0uL, empty.snapshotVersion())
            }
            db.execute("(transact [[:a :n 1]])")
            db.execute("(transact [[:b :n 2]])")
            val cursors = listOf(
                db.query(numbers) to 2,
                db.prepare(numbers).use { it.query() } to 2,
                db.query("(query [:find ?n :as-of 1 :where [?e :n ?n]])") to 1,
            )
            val version = db.beginWrite().use { tx ->
                tx.execute("(transact [[:c :n 3]])")
                val version = tx.commitWithVersion()
                error("[API-018]") { tx.commitWithVersion() }
                version
            }
            assertEquals(3uL, version)
            for ((opened, rows) in cursors) {
                opened.use { cursor ->
                    assertEquals(2uL, cursor.snapshotVersion())
                    assertEquals(rows, drain(cursor))
                    assertEquals(2uL, cursor.snapshotVersion())
                    cursor.release()
                    error("[API-018]") { cursor.snapshotVersion() }
                }
            }
            db.query(numbers).use { assertEquals(version, it.snapshotVersion()) }
            db.beginWrite().use { tx ->
                tx.execute(numbers)
                assertNull(tx.commitWithVersion())
            }
        }
    }

    @Test
    fun aUserFunctionCannotCallWhatRunsIt() {
        MiniGrafDb.openInMemory().use { db ->
            db.execute("(transact [[:a :n 1]])")
            var calls = 0
            var callback = {}
            db.registerPredicate("callback?", object : MiniGrafPredicate {
                override fun test(value: MiniGrafValue): Boolean {
                    callback()
                    return true
                }
            })
            val query = "(query [:find ?n :where [?e :n ?n] [(callback? ?n)]])"
            db.query(query).use { cursor ->
                callback = {
                    error("already reading a batch") { cursor.snapshotVersion() }
                    error("already reading a batch") { cursor.nextBatch(1) }
                    calls++
                }
                assertEquals("[[1]]", cursor.nextBatch(10))
                assertEquals(1uL, cursor.snapshotVersion())
            }
            db.beginWrite().use { tx ->
                tx.execute("(transact [[:b :n 2]])")
                callback = {
                    error("[INT-001]") { tx.commitWithVersion() }
                    calls++
                }
                tx.execute("(query [:find ?n :where [:b :n ?n] [(callback? ?n)]])")
                assertEquals(2uL, tx.commitWithVersion())
            }
            assertEquals(2, calls)
        }
    }

    @Test
    fun javaNumbersAreUnsigned() {
        assertEquals(BigInteger.TWO.pow(64) - BigInteger.ONE, ULong.MAX_VALUE.toBigInteger())
        assertEquals(BigInteger.ZERO, 0uL.toBigInteger())
    }
}
