package io.github.project_minigraf.minigraf;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.File;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** Checks the API reads naturally from Java, without the Kotlin Companion. */
class JavaInteropTest {

    @Test
    void openInMemoryFromJava() throws Exception {
        MiniGrafDb db = Minigraf.openInMemory();
        String result = db.execute("(transact [[:alice :name \"Alice\"]])");
        assertTrue(result.contains("transacted"), result);
    }

    @TempDir
    Path dir;

    @Test
    void cursorFactLogAndLogWriterFromJava() throws Exception {
        String src = dir.resolve("src.graph").toString();
        try (MiniGrafDb db = Minigraf.open(src)) {
            db.execute("(transact [[:a :n 1] [:b :n 2]])");
            db.execute("(retract [[:a :n 1]])");
            db.checkpoint();
        }

        MiniGrafDb ro = Minigraf.openWithOptions(src, Minigraf.options().readOnly(true).build());
        int rows = 0;
        try (MiniGrafCursor cursor = ro.query("(query [:find ?n :where [?e :n ?n]])")) {
            for (String batch : Minigraf.batches(cursor, 1)) {
                assertTrue(batch.startsWith("[["), batch);
                rows++;
            }
        }
        assertEquals(1, rows);
        MiniGrafException e = assertThrows(MiniGrafException.class, () -> ro.execute("(transact [[:c :n 3]])"));
        assertTrue(Minigraf.errorMessage(e).startsWith("[API-014]"));

        List<FactRecord> records = new ArrayList<>();
        try (MiniGrafFactLog log = ro.factLog(Minigraf.filter().attributes(":n").build())) {
            for (FactRecord r : Minigraf.records(log, 100)) {
                records.add(r);
            }
        }
        assertEquals(3, records.size());
        assertEquals(2L, records.get(records.size() - 1).getTxCount());
        assertEquals(Minigraf.VALID_TIME_FOREVER, records.get(0).getValidTo());

        String out = dir.resolve("out.graph").toString();
        try (MiniGrafLogWriter w = Minigraf.createLogWriter(out, Minigraf.options().build())) {
            w.appendBatch(records);
            w.advanceTxCount(ro.currentTxCount());
            w.finish();
        }
        MiniGrafDb copy = Minigraf.openWithOptions(out, Minigraf.options().readOnly(true).build());
        assertEquals(ro.currentTxCount(), copy.currentTxCount());

        String abandoned = dir.resolve("abandoned.graph").toString();
        try (MiniGrafLogWriter w = Minigraf.createLogWriter(abandoned, Minigraf.options().build())) {
            w.append(new FactRecord(records.get(0).getEntity(), ":n",
                    new MiniGrafValue.Int64(7L), 1L, 1L, 0L, Minigraf.VALID_TIME_FOREVER, true));
        }
        assertFalse(new File(abandoned).exists());
        assertFalse(new File(abandoned + ".partial").exists());
    }

    @Test
    void preparedQueryFromJava() throws Exception {
        MiniGrafDb db = Minigraf.openInMemory();
        db.execute("(transact [[:a :n 1] [:b :n 2] [:a :s \"x\"]])");
        MiniGrafPreparedQuery pq = db.prepare("(query [:find ?x :where [?e :n $n] [?e :n ?x]])");
        for (long n = 1; n <= 2; n++) {
            String result = Minigraf.execute(pq, Map.of("n", n));
            assertTrue(result.contains("\"results\":[[" + n + "]]"), result);
        }
        assertTrue(Minigraf.execute(pq, Map.of("n", 9)).contains("\"results\":[]"));

        try (MiniGrafCursor cursor = Minigraf.query(pq, Map.of("n", 1))) {
            int batches = 0;
            for (String batch : Minigraf.batches(cursor, 10)) {
                batches++;
            }
            assertEquals(1, batches);
        }

        MiniGrafPreparedQuery asOf = db.prepare("(query [:find ?x :as-of $t :where [?e :n ?x]])");
        assertTrue(Minigraf.execute(asOf, Map.of("t", Minigraf.txCount(1))).contains("[1]"));

        MiniGrafException e = assertThrows(MiniGrafException.class, () -> Minigraf.execute(pq, Map.of()));
        assertTrue(e instanceof MiniGrafException.Api);
        assertTrue(Minigraf.errorMessage(e).startsWith("[API-022]"));
        assertThrows(IllegalArgumentException.class, () -> Minigraf.execute(pq, Map.of("n", new Object())));
    }

    @Test
    void userFunctionsFromJava() throws Exception {
        MiniGrafDb db = Minigraf.openInMemory();
        db.execute("(transact [[:a :n 1] [:b :n 2] [:c :n 3]])");
        db.registerPredicate("odd?", v -> ((MiniGrafValue.Int64) v).getValue() % 2 == 1);
        assertTrue(db.execute("(query [:find ?n :where [?e :n ?n] [(odd? ?n)] [(> ?n 1)]])")
                .contains("\"results\":[[3]]"));

        db.registerAggregate("product", () -> new MiniGrafAccumulator() {
            private long product = 1;

            @Override
            public void step(MiniGrafValue v) {
                product *= ((MiniGrafValue.Int64) v).getValue();
            }

            @Override
            public MiniGrafValue finish(long count) {
                return new MiniGrafValue.Int64(product);
            }
        });
        assertTrue(db.execute("(query [:find (product ?n) :where [?e :n ?n]])").contains("\"results\":[[6]]"));

        // The interfaces declare no checked exception, so Java throws an unchecked one.
        db.registerPredicate("broken?", v -> {
            throw new IllegalArgumentException("from Java");
        });
        MiniGrafException e = assertThrows(MiniGrafException.class,
                () -> db.execute("(query [:find ?n :where [?e :n ?n] [(broken? ?n)]])"));
        assertTrue(e instanceof MiniGrafException.Query);
        assertEquals("[QRY-014] user function `broken?` failed: java.lang.IllegalArgumentException: from Java",
                Minigraf.errorMessage(e));
    }

    @Test
    void writeTransactionFromJava() throws Exception {
        MiniGrafDb db = Minigraf.openInMemory();
        db.execute("(transact [[:alice :name \"Alice\"]])");
        try (MiniGrafWriteTransaction tx = db.beginWriteWith(Minigraf.txOptions().chunkFacts(1000).build())) {
            tx.execute("(transact [[:bob :name \"Bob\"]])");
            assertTrue(tx.execute("(query [:find ?n :where [?e :name ?n]])").contains("Bob"));
            tx.commit();
        }
        try (MiniGrafWriteTransaction tx = db.beginWrite()) {
            tx.execute("(transact [[:carol :name \"Carol\"]])");
        }
        String all = db.execute("(query [:find ?n :where [?e :name ?n]])");
        assertTrue(all.contains("Bob"), all);
        assertFalse(all.contains("Carol"), "try-with-resources rolls back unless committed");
    }

    private static final String TARGET = "82958a33-8334-5ef8-ae38-de39ce3fab69";
    private static final String SOURCE = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
    private static final String INCOMING = "(transact [[#uuid \"" + SOURCE + "\" :edge #uuid \"" + TARGET
            + "\"] [#uuid \"" + SOURCE + "\" :other #uuid \"" + TARGET + "\"] [:alias :edge :target]])";

    private static void assertIncoming(MiniGrafWriteTransaction tx) throws Exception {
        IncomingRefs result = tx.incomingRefs(TARGET.toUpperCase(java.util.Locale.ROOT), Long.MAX_VALUE, Long.MAX_VALUE);
        assertTrue(result instanceof IncomingRefs.Complete);
        IncomingRefs.Complete complete = (IncomingRefs.Complete) result;
        assertEquals(2, complete.getLinks().size());
        Set<String> attributes = new java.util.HashSet<>();
        for (IncomingRef link : complete.getLinks()) {
            assertTrue(SOURCE.equals(link.getSource()), "canonical source UUID");
            attributes.add(link.getAttribute());
        }
        assertEquals(Set.of(":edge", ":other"), attributes);
        assertTrue(complete.getRecordsExamined() >= 2);
    }

    @Test
    void incomingRefsTypedOutcomesAndRetryFromJava() throws Exception {
        try (MiniGrafDb db = Minigraf.openInMemory(); MiniGrafWriteTransaction tx = db.beginWrite()) {
            IncomingRefs.Complete empty = (IncomingRefs.Complete) tx.incomingRefs(TARGET, 0, 0);
            assertTrue(empty.getLinks().isEmpty());
            assertEquals(0L, empty.getRecordsExamined());
            tx.execute(INCOMING);
            assertIncoming(tx); // A same-spelling Keyword is excluded.
            IncomingRefs.Exhausted links = (IncomingRefs.Exhausted) tx.incomingRefs(TARGET, 1, 100);
            assertEquals(IncomingRefBudget.LINKS, links.getBudget());
            assertTrue(links.getRecordsExamined() >= 2 && links.getRecordsExamined() <= 100);
            IncomingRefs.Exhausted records = (IncomingRefs.Exhausted) tx.incomingRefs(TARGET, 2, 1);
            assertEquals(IncomingRefBudget.RECORDS, records.getBudget());
            assertEquals(1L, records.getRecordsExamined());
            assertIncoming(tx);
        }
    }

    @Test
    void incomingRefsCommitReopenRollbackAndFinishedFromJava() throws Exception {
        String path = dir.resolve("incoming.graph").toString();
        try (MiniGrafDb db = Minigraf.open(path)) {
            try (MiniGrafWriteTransaction tx = db.beginWrite()) {
                tx.execute(INCOMING);
                assertIncoming(tx);
                tx.commit();
                MiniGrafException e = assertThrows(MiniGrafException.Api.class, () -> tx.incomingRefs(TARGET, 2, 100));
                assertTrue(Minigraf.errorMessage(e).startsWith("[API-018]"));
            }
            db.checkpoint();
        }
        try (MiniGrafDb db = Minigraf.open(path)) {
            try (MiniGrafWriteTransaction tx = db.beginWrite()) {
                assertIncoming(tx);
                tx.execute("(retract [[#uuid \"" + SOURCE + "\" :edge #uuid \"" + TARGET + "\"]])");
                IncomingRefs.Complete remaining = (IncomingRefs.Complete) tx.incomingRefs(TARGET, 2, 100);
                assertEquals(1, remaining.getLinks().size());
                assertEquals(":other", remaining.getLinks().get(0).getAttribute());
                tx.rollback();
                MiniGrafException e = assertThrows(MiniGrafException.Api.class, () -> tx.incomingRefs("invalid", -1, -1));
                assertTrue(Minigraf.errorMessage(e).startsWith("[API-018]"));
            }
            try (MiniGrafWriteTransaction tx = db.beginWrite()) {
                assertIncoming(tx);
            }
        }
    }

    @Test
    void incomingRefsInvalidArgumentsFromJava() throws Exception {
        try (MiniGrafDb db = Minigraf.openInMemory(); MiniGrafWriteTransaction tx = db.beginWrite()) {
            for (long[] budgets : new long[][] {{-1, 1}, {1, -1}}) {
                MiniGrafException e = assertThrows(MiniGrafException.Api.class,
                        () -> tx.incomingRefs(TARGET, budgets[0], budgets[1]));
                assertTrue(Minigraf.errorMessage(e).startsWith("[API-017]"));
            }
            MiniGrafException e = assertThrows(MiniGrafException.Api.class, () -> tx.incomingRefs("invalid", 1, 1));
            assertTrue(Minigraf.errorMessage(e).startsWith("[API-017]"));
            assertTrue(tx.isOpen());
        }
    }

    @Test
    void incomingRefsCallbackReentryFromJava() {
        assertTimeoutPreemptively(Duration.ofSeconds(10), () -> {
            try (MiniGrafDb db = Minigraf.openInMemory()) {
                db.execute("(transact [[:a :n 1]])");
                try (MiniGrafWriteTransaction tx = db.beginWrite()) {
                    List<String> seen = new ArrayList<>();
                    db.registerPredicate("incoming?", v -> {
                        for (String target : List.of(TARGET, "invalid")) {
                            MiniGrafException e = assertThrows(MiniGrafException.Other.class,
                                    () -> tx.incomingRefs(target, target.equals(TARGET) ? 2 : -1, 100));
                            seen.add(Minigraf.errorMessage(e).substring(1, 8));
                        }
                        return true;
                    });
                    tx.execute("(query [:find ?n :where [?e :n ?n] [(incoming? ?n)]])");
                    assertEquals(List.of("INT-001", "INT-001"), seen);
                    tx.commit();
                }
            }
        });
    }
}
