# CI artifact reuse and release retry policy

Ordinary CI uses a stable `ci` artifact suffix within one GitHub workflow run.
The `v2x-` prefix keeps the maintenance compatibility build separate from the
ordinary source build. Successful source-resolution job outputs pin both source
commits for partial retries; native producers, JAR assembly, and consumers use
those SHAs.

## What ordinary CI may reuse

A native artifact contains exactly its expected library and `ci-native.json`.
Before assembly modifies resources or starts Cargo/Gradle assembly, the adapter
requires all seven target directories and verifies each manifest's source and
workflow commits, repository/run, prefix, package version, resolved dependency,
normalized lockfile digest, target/Rust targets, filename, and binary digest.
Producer attempts may differ when these identities match. Missing or conflicting
artifacts fail verification; there is no fallback to another run or source line.

CI uploads can replace their stable names. A native-only retry replaces that
target's binary and manifest together; a JAR-only retry reuses all seven native
artifacts; a consumer-only retry downloads the existing distribution. Native and
JAR downloads use `github-token` and the action's default current repository/run.

## Toolchain scope

Mixed toolchain versions are acceptable for ordinary CI artifact reuse.
`dtolnay/rust-toolchain@stable` and `pip install ziglang cargo-zigbuild` remain
floating, so a retry can use a newer compiler or Zig toolchain than a retained
native. Compiler-version equality is intentionally not part of the reuse
identity. The manifests establish source, dependency, target, and byte identity;
they do not claim that all platforms used the same compiler release.

The existing native builds, consumer tests, JAR-content checks, and JAR rebuild
comparison still run. That rebuild comparison uses the same verified native
inputs within the assembly job; it does not prove native reproducibility across
compiler versions. Pinning or comparing toolchains would require a separate,
explicit build-policy change. This CI policy does not change release artifact
selection, overwrite behavior, provenance sealing, or recovery.

## Explicit release suffixes stay immutable

Releases and rehearsals pass the preparation attempt as `artifact-suffix` and
materialize its prepared source bundle. The explicit suffix always wins over
`ci`. Release native artifacts contain only the original binary; their separate
`{dependency, prepared_sha}` provenance receipts and sealing checks are unchanged.
Native, provenance, and distribution package uploads do not overwrite artifacts
under an explicit suffix.

The suffix identifies the **preparation attempt**, not necessarily the current
workflow attempt. If preparation succeeded in attempt 4 and a dependent job is
retried in workflow attempt 5, the release suffix remains `4`.

### Recovery after a partially successful producer

If a release native upload succeeds but its following provenance upload fails,
rerunning that producer will try to upload the same immutable native name and
can fail with a name conflict. JAR distribution/provenance uploads have the same
shape. This restriction predates the CI reuse fix and is preserved deliberately.

Before a release tag has been published, recover from that conflict by choosing
**Re-run all jobs** so `prepare` runs again and allocates a new preparation-attempt
suffix. All producers then rebuild for that new prepared set. Re-running only
the failed producer retains the old suffix and does not resolve the conflict.
Do not delete or overwrite the old release artifacts to work around it.

If a release tag already exists, follow the release workflow's authenticated
resume/reconciliation path using its original tested evidence. Do not retag or
replace the artifacts referenced by that release. Ordinary CI's permissive
replacement policy does not apply to either release recovery path.

## Acceptance and merge gate

Local fixture checks cover the manifest protocol, binary-only release assembly,
and workflow naming/source/overwrite contracts. Hosted acceptance must still
exercise a fresh patched run, a single-native retry, a JAR-only retry, and a
consumer-only retry, including the maintenance compatibility leg. Check that the
unaffected native artifact IDs and the resolved source SHA stay unchanged.

A review-only commit may include `[skip ci]` when hosted execution has explicitly
been deferred. Remove skip directives from **every PR commit message** before
merging, and perform hosted acceptance after CI is authorized. A squash merge
that includes commit messages or a rebase merge can otherwise carry a skip
directive onto `main` and suppress its push CI. Adding a clean final commit alone
does not remove directives from earlier messages.

An already-started pre-fix run retains its earlier workflow and artifact protocol.
Start one fresh run containing the patch before testing partial reuse. Expired
or deleted inputs require rebuilding the affected native outputs.
