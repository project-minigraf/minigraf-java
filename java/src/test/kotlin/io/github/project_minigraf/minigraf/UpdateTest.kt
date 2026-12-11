package io.github.project_minigraf.minigraf

import java.nio.file.Files
import java.util.UUID
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue
import org.junit.jupiter.api.Test

class UpdateTest {
    private val update = """(update [:where [?e :task/status :draft]
        :retract [[?e :task/status :draft]] :assert [[?e ${'$'}attr ${'$'}next]]
        :max-work ${'$'}work :max-writes ${'$'}writes])"""
    private val status = "(query [:find ?s :where [?e :task/status ?s] :order-by [?s]])"
    private fun statuses(value: String) = """{"results":[["$value"],["$value"],["$value"]],"variables":["?s"]}"""
    private fun code(code: String, call: () -> Unit) {
        val error = assertFailsWith<MiniGrafException> { call() }
        assertTrue(error.message!!.contains("[$code]"), error.message)
    }
    private fun update(tx: MiniGrafWriteTransaction, work: Long = 1000, writes: Long = 6) =
        tx.executeWith(update, "attr" to MiniGrafValue.Keyword(":task/status"),
            "next" to MiniGrafValue.Keyword(":ready"), "work" to work, "writes" to writes)

    @Test
    fun updatesCommitReopenRollbackAndScopeExit() {
        val dir = Files.createTempDirectory("minigraf-updates").toFile()
        val path = dir.resolve("update.graph").path
        try {
            MiniGrafDb.open(path).use { db ->
                code("API-028") { db.execute(update) }
                db.beginWrite().use { tx ->
                    tx.execute("(transact [[:a :task/status :draft] [:b :task/status :draft] [:c :task/status :draft]])")
                    code("QRY-016") { update(tx, work = 0) }
                    assertEquals(statuses(":draft"), tx.execute(status))
                    code("QRY-017") { update(tx, writes = 5) }
                    assertEquals(statuses(":draft"), tx.execute(status))
                    code("API-024") {
                        tx.executeWith(update, "attr" to ":status", "next" to MiniGrafValue.Keyword(":ready"),
                            "work" to 1000, "writes" to 6)
                    }
                    assertEquals("""{"ok":true}""", update(tx))
                    assertEquals(statuses(":ready"), tx.executeWith(status))
                    assertEquals(statuses(":ready"), tx.executeWith(
                        "(query [:find ?s :where [?e :task/status ?s] [(= ?s ${'$'}wanted)]])",
                        mapOf("wanted" to MiniGrafBindValue.Value(MiniGrafValue.Keyword(":ready")))))
                    tx.execute("(update [:where [?e :task/status :ready] :assert [[?e :seen true]] :max-work 1000 :max-writes 3])")
                    tx.commit()
                    code("API-018") { tx.executeWith("invalid", "bad" to MiniGrafBindValue.Entity("invalid")) }
                    code("API-018") { tx.execute(update) }
                }
            }
            MiniGrafDb.open(path).use { db ->
                assertEquals(statuses(":ready"), db.execute(status))
                for (explicit in listOf(false, true)) {
                    db.beginWrite().use { tx ->
                        tx.executeWith("(update [:where [?e :task/status :ready] :retract [[?e :task/status :ready]] :max-work 1000 :max-writes 3])")
                        assertEquals("""{"results":[],"variables":["?s"]}""", tx.execute(status))
                        if (explicit) tx.rollback()
                    }
                    assertEquals(statuses(":ready"), db.execute(status))
                }
            }
        } finally { dir.deleteRecursively() }
    }

    @Test
    fun updateStoredTypes() {
        MiniGrafDb.openInMemory().use { db ->
            val target = UUID.fromString("00000000-0000-0000-0000-000000000007")
            val text = "\"]) (transact [[:evil :n 1]])"
            db.beginWrite().use { tx ->
                tx.execute("(transact [[:e :seed 1]])")
                for (v in listOf(target, MiniGrafValue.Keyword(":$target"), target.toString(), text)) {
                    tx.executeWith("(update [:where [?e :seed 1] :assert [[?e :value ${'$'}v]] :max-work 100 :max-writes 1])", "v" to v)
                }
                assertEquals("""{"results":[["$target"]],"variables":["?v"]}""",
                    tx.executeWith("(query [:find ?v :where [?e :value ?v] [(ref? ?v)]])"))
                assertEquals("""{"results":[[":$target"]],"variables":["?v"]}""",
                    tx.executeWith("(query [:find ?v :where [?e :value ?v] [(keyword? ?v)]])"))
                assertEquals(1, (tx.incomingRefs(target.toString(), 1, 100) as IncomingRefs.Complete).links.size)
                tx.commit()
            }
            db.factLog(FactFilter(attributes = listOf(":value"))).use { log ->
                val actual = log.nextBatch(100)!!.map { it.value }.toSet()
                assertEquals(setOf(MiniGrafValue.Ref(target.toString()), MiniGrafValue.Keyword(":$target"),
                    MiniGrafValue.Text(target.toString()), MiniGrafValue.Text(text)), actual)
            }
        }
    }

    @Test
    fun updateQueryCallbackReentry() {
        MiniGrafDb.openInMemory().use { db ->
            db.beginWrite().use { tx ->
                var calls = 0
                db.registerPredicate("callback?", object : MiniGrafPredicate {
                    override fun test(value: MiniGrafValue): Boolean {
                        code("INT-001") { tx.execute("invalid") }
                        code("INT-001") { tx.executeWith("invalid", "bad" to MiniGrafBindValue.Entity("invalid")) }
                        code("INT-001") { tx.incomingRefs("invalid", -1, -1) }
                        code("INT-001") { tx.commit() }
                        code("INT-001") { tx.rollback() }
                        calls++
                        return true
                    }
                })
                tx.execute("(transact [[:a :task/status :draft]])")
                val q = "(query [:find ?s :where [?e :task/status ?s] [(callback? ?s)]])"
                val expected = """{"results":[[":draft"]],"variables":["?s"]}"""
                assertEquals(expected, tx.execute(q))
                assertEquals(expected, tx.executeWith(q))
                assertEquals(2, calls)
                update(tx)
                tx.commit()
            }
        }
    }
}
