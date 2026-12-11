package io.github.project_minigraf.minigraf;

import java.util.Map;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

public class UpdateJavaTest {
    @Test
    void typedUpdateAndQueryFromJava() throws Exception {
        try (MiniGrafDb db = Minigraf.openInMemory(); MiniGrafWriteTransaction tx = db.beginWrite()) {
            tx.execute("(transact [[:a :task/status :draft]])");
            String update = "(update [:where [?e :task/status :draft] :retract [[?e :task/status :draft]] "
                + ":assert [[?e $attr $next]] :max-work $work :max-writes $writes])";
            assertEquals("{\"ok\":true}", Minigraf.executeWith(tx, update, Map.of(
                "attr", new MiniGrafValue.Keyword(":task/status"), "next", new MiniGrafValue.Keyword(":ready"),
                "work", 1000L, "writes", 2)));
            assertEquals("{\"results\":[[\":ready\"]],\"variables\":[\"?s\"]}", Minigraf.executeWith(tx,
                "(query [:find ?s :where [?e :task/status ?s] [(= ?s $wanted)]])",
                Map.of("wanted", new MiniGrafValue.Keyword(":ready"))));
            tx.commit();
            MiniGrafException error = assertThrows(MiniGrafException.class,
                () -> Minigraf.executeWith(tx, "invalid", Map.of("bad", new MiniGrafBindValue.Entity("invalid"))));
            assertTrue(Minigraf.errorMessage(error).startsWith("[API-018]"));
        }
    }
}
