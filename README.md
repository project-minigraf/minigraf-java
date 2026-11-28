# minigraf-java

JVM binding for [Minigraf](https://github.com/project-minigraf/minigraf) — zero-config,
single-file, embedded bi-temporal graph database with Datalog queries.

## Installation

### Gradle (Kotlin DSL)

```kotlin
dependencies {
    implementation("io.github.project-minigraf:minigraf-jvm:2.0.8")
}
```

### Maven

```xml
<dependency>
    <groupId>io.github.project-minigraf</groupId>
    <artifactId>minigraf-jvm</artifactId>
    <version>2.0.8</version>
</dependency>
```

## Quick start

```kotlin
import io.github.project_minigraf.minigraf.MiniGrafDb

val db = MiniGrafDb.openInMemory()
val result = db.execute("""(transact [[:alice :name "Alice"]])""")
println(result)  // {"transacted":<tx id>}
```

From Java, use `io.github.project_minigraf.minigraf.Minigraf.openInMemory()` / `Minigraf.open(path)`.
See [java/README.md](java/README.md) for supported platforms and Java usage.

<!-- @since v3.0.0 -->
## Incoming references (v3)

Inside a write transaction, `incomingRefs(target, maxLinks, maxRecords)` returns a
typed `IncomingRefs.Complete` or `IncomingRefs.Exhausted`:

```kotlin
db.beginWrite().use { tx ->
    when (val result = tx.incomingRefs("82958a33-8334-5ef8-ae38-de39ce3fab69", 100, 10_000)) {
        is IncomingRefs.Complete -> {
            for (link in result.links) println("${link.source} ${link.attribute}")
            // Discovery is complete; stage any deletes here, then commit.
        }
        is IncomingRefs.Exhausted -> {
            println("Budget ${result.budget} exhausted after ${result.recordsExamined} records")
            // Retry with larger budgets or abandon the delete.
        }
    }
}
```

Import `io.github.project_minigraf.minigraf.IncomingRefs` for this example.
`maxLinks` bounds distinct `(source, attribute)` links; `maxRecords` bounds stored
fact versions examined across all layers, including superseded and retracted
versions. Both are nonnegative `Long` counts; zero is a real limit. Each outcome
reports `recordsExamined`. Exhaustion has **no partial link list**: require
`Complete` before deleting, and distinguish it from complete-empty.

The lookup reads earlier statements in this transaction and stages nothing. It
returns only stored scalar Ref values, excluding Keywords, Strings, set members
and rule-derived facts. Valid time is ignored, so future-dated and expired
assertions are included; the newest assertion or retraction decides whether a
link is live. Source UUID strings are canonical, attributes are strings, and
result order is unspecified. See [Java usage and errors](java/README.md#incoming-references-v3).

## Building from source

Requires Rust stable toolchain and JDK 17.

```bash
cargo build --release
cd java
./gradlew generateKotlinBindings copyLocalNative test
```

## Cascade release

This repo receives a `core-release` repository_dispatch from the minigraf monorepo
cascade whenever a new version of the `minigraf` core crate is published. The release
workflow pins the new version, commits, tags, builds native libraries for all supported
platforms, and publishes the fat JAR to Maven Central.

## License

MIT OR Apache-2.0
