# minigraf-java

Java and Kotlin bindings for [Minigraf](https://github.com/project-minigraf/minigraf).
Run bi-temporal Datalog queries in an embedded, single-file graph database.

## Installation

This guide uses the 3.x API. For a working 2.x install and imports, follow the
[stable guide](https://github.com/project-minigraf/minigraf-java/blob/v2.x/README.md).

The 3.x examples require the exact version shown below in
[Maven Central](https://central.sonatype.com/artifact/io.github.project-minigraf/minigraf-jvm).
If it is not published yet, use the stable guide instead.

### Gradle (Kotlin DSL)

```kotlin
dependencies {
    implementation("io.github.project-minigraf:minigraf-jvm:3.0.0-alpha")
}
```

### Maven

```xml
<dependency>
    <groupId>io.github.project-minigraf</groupId>
    <artifactId>minigraf-jvm</artifactId>
    <version>3.0.0-alpha</version>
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

The core cascade sends `core-release` with `client_payload.version` set to a full
tag such as `v3.0.0-alpha` or `v2.0.13`. After the branch move, the default-branch
workflow selects `main` for 3.x and the existing `v2.x` for 2.x, and updates only
that source branch. Missing branches and unsupported versions fail; Java's stale
pre-move `main` is never a source line. Production recovery must use the default
branch's workflow definition.

The workflow prepares an exact crates.io dependency, preserves its features, and
checks the locked build graph before building. It tests the source line, seven
native libraries, reproducible JAR and six consumer environments (including
Alpine) before creating the immutable tag. Maven keeps the full SemVer spelling:
`io.github.project-minigraf:minigraf-jvm:3.0.0-alpha`, with JNA 5.14.0 unchanged.
The 3.x generated bindings use `io.github.project_minigraf.minigraf`; 2.x uses
`uniffi.minigraf_ffi`. README installation versions are stamped on the selected
line. Consumers assert the selected Maven version, then run that line's contracts.

Retry with `gh workflow run release.yml --ref main -f version=<full-tag>` after the
move. Never delete or move a release tag. Recovery authenticates the original
tested artifacts and their run evidence, retained for 90 days, and compares public
Maven bytes and checksums. A complete exact public match skips Portal queries,
rebuilds and uploads. For missing or partial publication, matching pending or
published Central deployments are recognized and are not submitted again.
The Portal lookup shares Java and Android's namespace; unindexed deployments are
re-read up to 20 times, 15 seconds apart (plus request time). Only an identified different coordinate is ignored. An unresolved deployment,
even if it disappears from later reads, fails closed with its ID after the bound;
retry later after checking Central Portal. API errors fail immediately, never as absence.
Missing evidence or conflicting bytes fail closed. Any required rebuild, including
the final signed publication bundle's unsigned files, must match the original digests. Every successful retry ends with
an exact-version registry consumer test; failures retain `release-broken` reporting.

When public files are missing or incomplete, a matching `FAILED` deployment stops
recovery with its ID before downloading deployment files.
Inspect that deployment's validation errors in Central Portal and preserve its
files if requesting Sonatype support. Automation never drops it or resubmits it.
An operator may remove only the confirmed failed, unpublished deployment after
resolving its cause, following [Sonatype's recovery guidance](https://central.sonatype.org/publish/publish-portal-api/#publish-or-drop-the-deployment),
then retry the same tag using the retained tested artifacts. Never remove public
artifacts or change the tested unsigned bytes to force recovery; a required byte
change needs a separately tested release. An identified `FAILED` deployment for
the other artifact is ignored. A user-managed `VALIDATED` deployment may still
need its original manual publish action.

Before the move, manually dispatch the proposed workflow ref with
`rehearsal=true`, `version=v3.0.0-alpha`, `source_alias=v3` and `candidate=<full-core-SHA>`.
For 2.x use `version=v2.0.12`, `source_alias=v2.x`, and no candidate. Rehearsals
always prepare anew, carry source commits in Git bundles, and record workflow,
source, dependency, artifact and consumer evidence. They push no refs and skip
tagging, publishing and issue reporting. The 3.x candidate is recorded as Git
source with its actual crate version, not as a released alpha crate.

## License

MIT OR Apache-2.0
