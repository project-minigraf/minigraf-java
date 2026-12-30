package io.github.project_minigraf.minigraf;

import java.math.BigInteger;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

public class VersionJavaTest {
    @Test
    void versionsFromJava() throws Exception {
        String numbers = "(query [:find ?n :where [?e :n ?n]])";
        try (MiniGrafDb db = Minigraf.openInMemory()) {
            try (MiniGrafWriteTransaction tx = db.beginWrite()) {
                tx.execute("(transact [[:a :n 1]])");
                BigInteger version = Minigraf.commitWithVersion(tx);
                assertEquals(BigInteger.ONE, version);
                MiniGrafException error = assertThrows(MiniGrafException.class, () -> Minigraf.commitWithVersion(tx));
                assertTrue(Minigraf.errorMessage(error).startsWith("[API-018]"));
            }
            try (MiniGrafWriteTransaction tx = db.beginWrite()) {
                tx.execute(numbers);
                assertNull(Minigraf.commitWithVersion(tx));
            }
            try (MiniGrafCursor cursor = db.query(numbers)) {
                assertEquals(BigInteger.ONE, Minigraf.snapshotVersion(cursor));
                List<String> batches = new ArrayList<>();
                Minigraf.batches(cursor, 1).forEach(batches::add);
                assertEquals(List.of("[[1]]"), batches);
                assertEquals(BigInteger.ONE, Minigraf.snapshotVersion(cursor));
                cursor.release();
                MiniGrafException error = assertThrows(MiniGrafException.class, () -> Minigraf.snapshotVersion(cursor));
                assertTrue(Minigraf.errorMessage(error).startsWith("[API-018]"));
            }
        }
    }
}
