"""Offline acceptance fixtures for partial retries of the Java native matrix.

The libraries below are deliberately small byte streams.  These tests exercise
artifact identity and selection, without invoking Cargo, Gradle, Git or CI.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import java_release as pipeline
from release import ReleaseError


class CiNativeArtifacts(unittest.TestCase):
    SOURCE_SHA = 'b' * 40
    WORKFLOW_SHA = 'a' * 40
    VERSION = '0.0.0-ci'
    PREFIX = 'v2x-ci-'
    DEPENDENCY = {
        'kind': 'git',
        'revision': 'c' * 40,
        'version': '2.0.12',
        'features': ['default'],
    }

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'source'
        self.staging = self.root / 'natives-staging'
        self.receipts = self.root / 'receipts'
        for directory in [self.source, self.staging, self.receipts]:
            directory.mkdir()
        self.lock = b'version = 4\n# fixed fixture lockfile\n'
        (self.source / 'Cargo.lock').write_bytes(self.lock)
        self.write_json(self.receipts / 'provenance-jar.json', self.provenance())
        environment = patch.dict(os.environ, {
            'GITHUB_REPOSITORY': 'project-minigraf/minigraf-java',
            'GITHUB_WORKFLOW_SHA': self.WORKFLOW_SHA,
            'GITHUB_SHA': self.WORKFLOW_SHA,
            'GITHUB_RUN_ID': '12345',
            'GITHUB_RUN_ATTEMPT': '5',
        })
        environment.start()
        self.addCleanup(environment.stop)

        def git_head(args, cwd=None, capture=False):
            self.assertEqual(args, ['git', 'rev-parse', 'HEAD'])
            self.assertEqual(cwd, self.source)
            self.assertTrue(capture)
            return self.SOURCE_SHA

        command = patch.object(pipeline, 'command', side_effect=git_head)
        self.command = command.start()
        self.addCleanup(command.stop)
        no_process = patch.object(pipeline.storage, 'run',
                                  side_effect=AssertionError('external process called'))
        no_process.start()
        self.addCleanup(no_process.stop)

    def provenance(self):
        return {'prepared_sha': self.SOURCE_SHA, 'dependency': self.DEPENDENCY}

    @staticmethod
    def write_json(path, value):
        path.write_text(json.dumps(value), encoding='utf-8')

    def artifact(self, target):
        return self.staging / (self.PREFIX + 'native-' + target)

    def manifest(self, target='universal2'):
        return self.artifact(target) / 'ci-native.json'

    def record_target(self, target, attempt):
        out = self.source / 'out'
        if out.exists():
            shutil.rmtree(out)
        out.mkdir()
        name = Path(pipeline.NATIVES[target]).name
        content = f'{target}: native bytes from attempt {attempt}\n'.encode()
        (out / name).write_bytes(content)
        receipt = self.receipts / f'provenance-{target}.json'
        self.write_json(receipt, self.provenance())
        with patch.dict(os.environ, GITHUB_RUN_ATTEMPT=str(attempt)):
            pipeline.record_ci_native(self.source, self.receipts, target,
                                      self.VERSION, self.PREFIX)
        artifact = self.artifact(target)
        if artifact.exists():
            shutil.rmtree(artifact)
        shutil.copytree(out, artifact)
        return content

    def record_set(self, attempt):
        for target in pipeline.NATIVES:
            self.record_target(target, attempt)

    def verify(self):
        pipeline.verify_ci_natives(self.source, self.staging, self.receipts,
                                   self.VERSION, self.PREFIX)

    def snapshot(self, root):
        return {str(path.relative_to(root)): path.read_bytes()
                for path in root.rglob('*') if path.is_file()}

    def test_fresh_run_accepts_all_seven_targets(self):
        self.record_set(1)
        with patch.dict(os.environ, GITHUB_RUN_ATTEMPT='1'):
            self.verify()
        self.assertEqual(len(list(self.staging.iterdir())), 7)

    def test_manifest_binds_bytes_source_target_and_workflow_without_changing_release_receipt(self):
        content = self.record_target('universal2', 5)
        manifest = json.loads(self.manifest().read_text())
        expected = {
            'schema': 1,
            'source_sha': self.SOURCE_SHA,
            'workflow_sha': self.WORKFLOW_SHA,
            'repository': 'project-minigraf/minigraf-java',
            'artifact_prefix': self.PREFIX,
            'version': self.VERSION,
            'lock_sha256': hashlib.sha256(self.lock).hexdigest(),
            'dependency': self.DEPENDENCY,
            'target': 'universal2',
            'rust_targets': ['aarch64-apple-darwin', 'x86_64-apple-darwin'],
            'filename': 'libminigraf_ffi.dylib',
            'sha256': hashlib.sha256(content).hexdigest(),
        }
        for field, value in expected.items():
            with self.subTest(field=field):
                self.assertEqual(manifest[field], value)
        self.assertEqual(str(manifest['run_id']), '12345')
        self.assertEqual(int(manifest['run_attempt']), 5)
        self.assertEqual(json.loads((self.receipts / 'provenance-universal2.json').read_text()),
                         self.provenance())

    def test_partial_macos_retry_accepts_six_attempt_four_and_one_attempt_five(self):
        self.record_set(4)
        unchanged = {target: self.snapshot(self.artifact(target))
                     for target in pipeline.NATIVES if target != 'universal2'}
        self.record_target('universal2', 5)
        self.verify()
        for target, expected in unchanged.items():
            with self.subTest(target=target):
                self.assertEqual(self.snapshot(self.artifact(target)), expected)
                self.assertEqual(int(json.loads(self.manifest(target).read_text())['run_attempt']), 4)
        self.assertEqual(int(json.loads(self.manifest().read_text())['run_attempt']), 5)

    def test_assembly_only_retry_accepts_unchanged_earlier_manifests(self):
        self.record_set(4)
        before = self.snapshot(self.staging)
        self.verify()
        self.assertEqual(self.snapshot(self.staging), before)

    def test_wrong_manifest_identity_is_rejected(self):
        self.record_set(4)
        path = self.manifest()
        original = json.loads(path.read_text())
        mutations = {
            'schema': 2,
            'source_sha': 'd' * 40,
            'workflow_sha': 'e' * 40,
            'repository': 'project-minigraf/other-binding',
            'run_id': '54321',
            'artifact_prefix': 'ci-',
            'version': '0.0.1-ci',
            'lock_sha256': '0' * 64,
            'dependency': {'kind': 'git', 'revision': 'f' * 40},
            'target': 'x86_64-unknown-linux-gnu',
            'rust_targets': ['aarch64-apple-darwin'],
            'filename': 'wrong.dylib',
            'sha256': '0' * 64,
            'unexpected': None,
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                self.write_json(path, dict(original, **{field: value}))
                diagnostic = f"universal2: manifest mismatch: ['{field}']"
                with self.assertRaisesRegex(ReleaseError, re.escape(diagnostic)):
                    self.verify()
        self.write_json(path, original)
        self.verify()

    def test_zero_and_future_attempts_are_rejected(self):
        self.record_set(4)
        path = self.manifest()
        original = json.loads(path.read_text())
        for attempt in [0, -1, 6, True, 4.0, '4']:
            with self.subTest(attempt=attempt):
                self.write_json(path, dict(original, run_attempt=attempt))
                with self.assertRaisesRegex(ReleaseError,
                                            'universal2: invalid or future producer attempt'):
                    self.verify()

    def test_changed_binary_is_rejected_even_with_unchanged_identity(self):
        self.record_set(4)
        (self.artifact('universal2') / 'libminigraf_ffi.dylib').write_bytes(b'changed bytes')
        with self.assertRaisesRegex(ReleaseError,
                                    r"universal2: manifest mismatch: \['sha256'\]"):
            self.verify()

    def test_current_source_lock_change_is_rejected(self):
        self.record_set(4)
        (self.source / 'Cargo.lock').write_bytes(self.lock + b'# changed\n')
        with self.assertRaisesRegex(ReleaseError,
                                    r"universal2: manifest mismatch: \['lock_sha256'\]"):
            self.verify()

    def test_missing_target_and_empty_download_are_rejected(self):
        self.record_set(4)
        expected_names = sorted(path.name for path in self.staging.iterdir())
        shutil.rmtree(self.artifact('universal2'))
        diagnostic = "missing targets: ['v2x-ci-native-universal2']; unexpected entries: []"
        with self.assertRaisesRegex(ReleaseError, re.escape(diagnostic)):
            self.verify()
        for path in self.staging.iterdir():
            shutil.rmtree(path)
        diagnostic = f'missing targets: {expected_names}; unexpected entries: []'
        with self.assertRaisesRegex(ReleaseError, re.escape(diagnostic)):
            self.verify()

    def test_extra_or_duplicate_target_directory_is_rejected(self):
        self.record_set(4)
        for name in [self.PREFIX + 'native-unexpected',
                     self.PREFIX + 'native-universal2-copy',
                     'ci-native-universal2']:
            with self.subTest(name=name):
                extra = self.staging / name
                shutil.copytree(self.artifact('universal2'), extra)
                diagnostic = f"missing targets: []; unexpected entries: ['{name}']"
                with self.assertRaisesRegex(ReleaseError, re.escape(diagnostic)):
                    self.verify()
                shutil.rmtree(extra)

    def test_unexpected_files_are_rejected(self):
        self.record_set(4)
        native_diagnostic = 'universal2: expected exactly the native binary and ci-native.json'
        for path, diagnostic in [
                (self.artifact('universal2') / 'extra.dylib', native_diagnostic),
                (self.artifact('universal2') / 'nested' / 'extra.json', native_diagnostic),
                (self.staging / 'unexpected.txt',
                 "missing targets: []; unexpected entries: ['unexpected.txt']")]:
            with self.subTest(path=str(path)):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'unexpected')
                with self.assertRaisesRegex(ReleaseError, re.escape(diagnostic)):
                    self.verify()
                path.unlink()
                if path.parent.name == 'nested':
                    path.parent.rmdir()

    def test_missing_malformed_or_incomplete_manifest_is_rejected(self):
        self.record_set(4)
        path = self.manifest()
        original = path.read_bytes()
        path.unlink()
        with self.assertRaisesRegex(ReleaseError,
                                    'universal2: expected exactly the native binary and ci-native.json'):
            self.verify()
        incomplete = json.loads(original)
        del incomplete['source_sha']
        cases = [
            (b'not JSON', 'universal2: Expecting value:'),
            (b'[]', 'universal2: native manifest is not an object'),
            (b'{}', 'universal2: invalid or future producer attempt'),
            (json.dumps(incomplete).encode(), "universal2: manifest mismatch: ['source_sha']"),
        ]
        for contents, diagnostic in cases:
            with self.subTest(contents=contents):
                path.write_bytes(contents)
                with self.assertRaisesRegex(ReleaseError, re.escape(diagnostic)):
                    self.verify()
        path.write_bytes(original)
        self.verify()

    def test_jar_reference_must_match_checked_out_source(self):
        self.record_set(4)
        receipt = self.receipts / 'provenance-jar.json'
        self.write_json(receipt, dict(self.provenance(), prepared_sha='d' * 40))
        diagnostic = f'{receipt}: source differs from guarded commit {self.SOURCE_SHA}'
        with self.assertRaisesRegex(ReleaseError, re.escape(diagnostic)):
            self.verify()

    def test_record_rejects_provenance_for_a_different_source(self):
        self.record_target('universal2', 4)
        receipt = self.receipts / 'provenance-universal2.json'
        self.write_json(receipt, dict(self.provenance(), prepared_sha='d' * 40))
        diagnostic = f'{receipt}: source differs from guarded commit {self.SOURCE_SHA}'
        with self.assertRaisesRegex(ReleaseError, re.escape(diagnostic)):
            pipeline.record_ci_native(self.source, self.receipts, 'universal2',
                                      self.VERSION, self.PREFIX)

    def test_prepared_release_cannot_enter_either_ci_reuse_stage(self):
        prepared = self.root / 'prepared'
        prepared.mkdir()
        self.write_json(prepared / 'plan.json', {'prepared_sha': self.SOURCE_SHA})
        environment = {
            'REUSE_CI_NATIVES': 'true',
            'NATIVE_TARGET': 'universal2',
            'VERSION': self.VERSION,
            'ARTIFACT_PREFIX': self.PREFIX,
        }
        for stage in ['ci-native', 'assemble']:
            argv = ['java_release.py', '--source', str(self.source),
                    '--prepared', str(prepared), '--receipts', str(self.receipts), stage]
            with self.subTest(stage=stage), patch.dict(os.environ, environment), \
                    patch.object(sys, 'argv', argv), \
                    patch.object(pipeline, 'record_ci_native') as record, \
                    patch.object(pipeline, 'assemble') as assemble:
                with self.assertRaisesRegex(ReleaseError,
                                            '^prepared releases require an explicit artifact suffix$'):
                    pipeline.main()
                record.assert_not_called()
                assemble.assert_not_called()

    def test_release_assemble_default_does_not_verify_or_require_ci_manifests(self):
        version = '3.0.0-alpha'
        base = 'minigraf-jvm-' + version
        expected_natives = {}
        for target, relative in pipeline.NATIVES.items():
            artifact = self.staging / ('5-native-' + target)
            artifact.mkdir()
            content = f'release native for {target}\n'.encode()
            (artifact / Path(relative).name).write_bytes(content)
            expected_natives[relative] = content

        contract = self.source / 'consumer-test/src/test/kotlin/QuickstartTest.kt'
        contract.parent.mkdir(parents=True)
        contract.write_text('import uniffi.minigraf_ffi.MiniGrafDb\n')
        resources = self.source / 'java/src/main/resources/natives'
        resources.mkdir(parents=True)
        (resources / 'stale-native.so').write_bytes(b'replaced during assembly')
        built = self.source / 'java/build/m2' / pipeline.GROUP_PATH / version

        def write_jar(path, entries):
            with zipfile.ZipFile(path, 'w') as archive:
                for name, content in sorted(entries.items()):
                    archive.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), content)

        def fake_build(args, cwd=None, capture=False):
            self.assertEqual(cwd, self.source)
            if args[0] == 'cargo':
                return None
            self.assertEqual(args[0:2], ['bash', 'java/gradlew'])
            built.mkdir(parents=True, exist_ok=True)
            entries = {'uniffi/minigraf_ffi/MiniGrafDb.class': b'fixture class',
                       'META-INF/MANIFEST.MF': b'Manifest-Version: 1.0\r\n'}
            entries.update({'natives/' + name: content
                            for name, content in self.snapshot(resources).items()})
            write_jar(built / (base + '.jar'), entries)
            for suffix in ['-sources.jar', '-javadoc.jar']:
                write_jar(built / (base + suffix), {'fixture.txt': b'fixture'})
            (built / (base + '.pom')).write_text(
                '<project><groupId>io.github.project-minigraf</groupId>'
                '<artifactId>minigraf-jvm</artifactId><version>' + version + '</version>'
                '<dependencies><dependency><groupId>net.java.dev.jna</groupId>'
                '<artifactId>jna</artifactId><version>5.14.0</version><scope>runtime</scope>'
                '</dependency></dependencies></project>')
            (built / (base + '.module')).write_text('{}')

        dist = self.root / 'dist'
        with patch.object(pipeline, 'command', side_effect=fake_build):
            pipeline.assemble(self.source, self.staging, dist, version, '5-')

        self.assertEqual(self.snapshot(resources), expected_natives)
        self.assertFalse(list(self.staging.rglob('ci-native.json')))
        self.assertEqual(set(self.snapshot(dist)),
                         {base + suffix for suffix in
                          ['.jar', '-sources.jar', '-javadoc.jar', '.pom', '.module']})
        with zipfile.ZipFile(dist / (base + '.jar')) as archive:
            actual = {name.removeprefix('natives/'): archive.read(name)
                      for name in archive.namelist() if name.startswith('natives/')}
        self.assertEqual(actual, expected_natives)

    def test_verification_failure_precedes_namespace_resources_and_build_mutations(self):
        self.record_set(4)
        shutil.rmtree(self.artifact('universal2'))
        resources = self.source / 'java/src/main/resources/natives'
        resources.mkdir(parents=True)
        sentinel = resources / 'keep.txt'
        sentinel.write_bytes(b'existing resources must survive')
        dist = self.root / 'dist'
        dist.mkdir()
        (dist / 'keep.jar').write_bytes(b'existing output must survive')
        source_before = self.snapshot(self.source)
        dist_before = self.snapshot(dist)
        with patch.object(pipeline, 'namespace', side_effect=AssertionError('namespace called')) as namespace, \
                patch.object(pipeline, 'locked_command', side_effect=AssertionError('build called')) as build, \
                patch.object(pipeline, 'gradle', side_effect=AssertionError('Gradle called')) as gradle:
            diagnostic = "missing targets: ['v2x-ci-native-universal2']; unexpected entries: []"
            with self.assertRaisesRegex(ReleaseError, re.escape(diagnostic)):
                pipeline.assemble(self.source, self.staging, dist, self.VERSION,
                                  self.PREFIX, ci_receipts=self.receipts)
            namespace.assert_not_called()
            build.assert_not_called()
            gradle.assert_not_called()
        self.assertEqual(self.snapshot(self.source), source_before)
        self.assertEqual(self.snapshot(dist), dist_before)


if __name__ == '__main__':
    unittest.main()
