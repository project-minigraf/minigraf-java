import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import java_release as pipeline
import release
import storage
import re
from release import ReleaseError


class JavaArtifacts(unittest.TestCase):
    def test_stamp_both_readmes_preserves_other_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'java').mkdir()
            text = '''implementation("io.github.project-minigraf:minigraf-jvm:2.0.12")
<dependency><groupId>io.github.project-minigraf</groupId><artifactId>minigraf-jvm</artifactId><version>2.0.12</version></dependency>
<dependency><artifactId>jna</artifactId><version>5.14.0</version></dependency>
'''
            for path in ['README.md', 'java/README.md']:
                (root / path).write_text(text)
            for version in ['3.0.0-alpha', '3.0.0']:
                pipeline.stamp_java(root, {'semver': version})
                for path in ['README.md', 'java/README.md']:
                    self.assertEqual((root / path).read_text(), text.replace('2.0.12', version))

    def test_stamp_preserves_coordinate_punctuation(self):
        template = '''implementation("io.github.project-minigraf:minigraf-jvm:{version}")
implementation 'io.github.project-minigraf:minigraf-jvm:{version}'
<dependency><artifactId>minigraf-jvm</artifactId><version>{version}</version></dependency>
<dependency><artifactId>jna</artifactId><version>5.14.0</version></dependency>
`io.github.project-minigraf:minigraf-jvm:{version}`, with JNA 5.14.0 unchanged.
(io.github.project-minigraf:minigraf-jvm:{version})
Use io.github.project-minigraf:minigraf-jvm:{version}.
<code>io.github.project-minigraf:minigraf-jvm:{version}</code>
'''
        cases = [
            ('3.0.0-alpha', '3.0.0-alpha'),
            ('3.0.0-alpha', '3.0.0-beta'),
            ('3.0.0-alpha', '3.0.0'),
            ('2.0.13', '2.0.14'),
            ('3.0.0-rc1', '3.0.0'),
            ('3.0.0-alpha.1-+build.2-', '3.0.0'),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'java').mkdir()
            paths = [root / 'README.md', root / 'java/README.md']
            for source_version, version in cases:
                with self.subTest(source_version=source_version, version=version):
                    for path in paths:
                        path.write_text(template.format(version=source_version))
                    pipeline.stamp_java(root, {'semver': version})
                    expected = template.format(version=version)
                    for path in paths:
                        self.assertEqual(path.read_text(), expected, str(path.relative_to(root)))

    def test_stamp_accepts_gradle_installation_forms(self):
        coordinate = 'io.github.project-minigraf:minigraf-jvm:3.0.0-alpha'
        snippets = [
            f'    implementation("{coordinate}")',
            f"implementation ( '{coordinate}' ); // install MiniGraf",
            f'implementation "{coordinate}"',
            f"implementation '{coordinate}';",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'java').mkdir()
            paths = [root / 'README.md', root / 'java/README.md']
            for snippet in snippets:
                with self.subTest(snippet=snippet):
                    text = snippet + '''
<dependency><artifactId>minigraf-jvm</artifactId><version>3.0.0-alpha</version></dependency>
<dependency><artifactId>jna</artifactId><version>5.14.0</version></dependency>
'''
                    for path in paths:
                        path.write_text(text)
                    pipeline.stamp_java(root, {'semver': '3.0.0'})
                    for path in paths:
                        self.assertEqual(path.read_text(), text.replace('3.0.0-alpha', '3.0.0'))

    def test_stamp_requires_a_gradle_installation_coordinate_in_each_readme(self):
        coordinate = 'io.github.project-minigraf:minigraf-jvm:3.0.0-alpha'
        missing_or_invalid = [
            '',
            f'// implementation("{coordinate}")',
            f'Example: `implementation("{coordinate}")`',
            'implementation("net.java.dev.jna:jna:5.14.0")',
            f'''implementation("{coordinate}')''',
            f'implementation("{coordinate}"',
            'implementation("io.github.project-minigraf:minigraf-jvm:3.0")',
        ]
        suffix = f'''
Example: `{coordinate}`, with JNA 5.14.0 unchanged.
<dependency><artifactId>minigraf-jvm</artifactId><version>3.0.0-alpha</version></dependency>
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'java').mkdir()
            paths = [root / 'README.md', root / 'java/README.md']
            for invalid_path in paths:
                for snippet in missing_or_invalid:
                    with self.subTest(path=str(invalid_path.relative_to(root)), snippet=snippet):
                        for path in paths:
                            path.write_text(f'implementation("{coordinate}")' + suffix)
                        invalid = snippet + suffix
                        invalid_path.write_text(invalid)
                        with self.assertRaisesRegex(ReleaseError, 'missing minigraf-jvm installation coordinate'):
                            pipeline.stamp_java(root, {'semver': '3.0.0'})
                        self.assertEqual(invalid_path.read_text(), invalid)

    def test_stamp_preserves_actual_readmes_outside_installation_versions(self):
        def mask_installation_versions(text):
            text = re.sub(r'(?m)^([ \t]*implementation[ \t]*(?:\([ \t]*)?["\']'
                          r'io\.github\.project-minigraf:minigraf-jvm:)[^"\'\r\n]+',
                          r'\1VERSION', text)
            return re.sub(r'(<artifactId>minigraf-jvm</artifactId>\s*<version>)[^<]+',
                          r'\1VERSION', text)

        repository = Path(__file__).resolve().parents[1]
        originals = {name: (repository / name).read_text() for name in ['README.md', 'java/README.md']}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'java').mkdir()
            for name, original in originals.items():
                (root / name).write_text(original)
            pipeline.stamp_java(root, {'semver': '3.0.0'})
            for name, original in originals.items():
                with self.subTest(readme=name):
                    text = (root / name).read_text()
                    self.assertEqual(mask_installation_versions(text), mask_installation_versions(original))
                    self.assertRegex(text, r'(?m)^[ \t]*implementation[^\r\n]*["\']'
                                     r'io\.github\.project-minigraf:minigraf-jvm:3\.0\.0["\']')
                    self.assertRegex(text, r'<artifactId>minigraf-jvm</artifactId>\s*<version>3\.0\.0</version>')

    def test_resolved_version_and_jna_not_requested_version(self):
        pipeline.check_resolution('MINIGRAF_RESOLVED=3.0.0-alpha\nJNA_RESOLVED=5.14.0', '3.0.0-alpha')
        for value in ['MINIGRAF_RESOLVED=3.0.0-beta\nJNA_RESOLVED=5.14.0',
                      'io.github.project-minigraf:minigraf-jvm:3.0.0-alpha -> 3.0.0-beta',
                      'MINIGRAF_RESOLVED=3.0.0-alpha',
                      'MINIGRAF_RESOLVED=3.0.0-alpha\nMINIGRAF_RESOLVED=3.0.0-beta\nJNA_RESOLVED=5.14.0']:
            with self.subTest(value=value), self.assertRaisesRegex(ReleaseError, 'resolved|JNA'):
                pipeline.check_resolution(value, '3.0.0-alpha')

    def test_namespace_comes_from_source_contract_and_missing_config_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            consumer = root / 'consumer-test/src/test/kotlin/QuickstartTest.kt'
            consumer.parent.mkdir(parents=True)
            consumer.write_text('import uniffi.minigraf_ffi.MiniGrafDb\n')
            self.assertEqual(pipeline.namespace(root), 'uniffi/minigraf_ffi')
            consumer.write_text('import io.github.project_minigraf.minigraf.MiniGrafDb\n')
            with self.assertRaisesRegex(ReleaseError, 'uniffi.toml'):
                pipeline.namespace(root)
            (root / 'uniffi.toml').write_text('[bindings.kotlin]\npackage_name="io.github.project_minigraf.minigraf"\n')
            self.assertEqual(pipeline.namespace(root), 'io/github/project_minigraf/minigraf')

    def test_rebuild_requires_exact_original_files_and_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'a.jar').write_bytes(b'original')
            expected = {'a.jar': hashlib.sha256(b'original').hexdigest()}
            pipeline.compare_rebuild(expected, root)
            for name, value in [('a.jar', b'changed'), ('b.pom', b'extra')]:
                (root / name).write_bytes(value)
                with self.assertRaisesRegex(ReleaseError, 'recovery-conflict'):
                    pipeline.compare_rebuild(expected, root)
                (root / name).unlink()
                (root / 'a.jar').write_bytes(b'original')


class Central(unittest.TestCase):
    def setUp(self):
        self.version = '3.0.0-alpha'
        self.name = 'minigraf-jvm-3.0.0-alpha.jar'
        self.digest = hashlib.sha256(b'original').hexdigest()

    def test_matching_published_pending_and_absent_decisions(self):
        original = {self.name: self.digest}
        self.assertEqual(pipeline.central_decision(original, original, []), 'published')
        self.assertEqual(pipeline.central_decision(original, {}, []), 'upload')
        for state in ['PENDING', 'VALIDATING', 'VALIDATED', 'PUBLISHING', 'PUBLISHED']:
            deployment = {'deploymentId': 'id', 'deploymentState': state, 'files': original}
            self.assertEqual(pipeline.central_decision(original, {}, [deployment]), 'existing')
        for deployment in [{'deploymentId': 'bad', 'deploymentState': 'FAILED', 'files': original},
                           {'deploymentId': 'bad', 'deploymentState': 'VALIDATED', 'files': {self.name: 'a' * 64}}]:
            with self.assertRaisesRegex(ReleaseError, 'recovery-conflict'):
                pipeline.central_decision(original, {}, [deployment])
        with self.assertRaisesRegex(ReleaseError, self.name):
            pipeline.central_decision(original, {self.name: 'a' * 64}, [])

    def test_registry_errors_are_never_absence(self):
        from urllib.error import HTTPError
        for code in [401, 403, 429, 500]:
            with patch('urllib.request.urlopen', side_effect=HTTPError('url', code, '', {}, None)):
                with self.assertRaisesRegex(ReleaseError, str(code)):
                    pipeline.maven_files(self.version, [self.name])

    def test_checksum_and_bytes_must_agree(self):
        def response(request, **kwargs):
            return io.BytesIO(b'original' if request.full_url.endswith('.jar') else b'f' * 64)
        with patch('urllib.request.urlopen', side_effect=response):
            with self.assertRaisesRegex(ReleaseError, self.name):
                pipeline.maven_files(self.version, [self.name])

    def test_pagination_finds_coordinate_and_checks_pending_bytes(self):
        purl = 'pkg:maven/io.github.project-minigraf/minigraf-jvm@3.0.0-alpha'
        pages = [dict(page=0, pageCount=2, deployments=[]), dict(page=1, pageCount=2, deployments=[
            dict(deploymentId='id', deploymentName='bundle', deploymentState='VALIDATED',
                 deploymentComponents=[dict(purl=purl)])])]
        def response(request, **kwargs):
            if '/download/' in request.full_url:
                return io.BytesIO(b'original')
            return io.BytesIO(json.dumps(pages.pop(0)).encode())
        with patch.dict(os.environ, CENTRAL_TOKEN_USERNAME='user', CENTRAL_TOKEN_PASSWORD='password'), patch('urllib.request.urlopen', side_effect=response):
            result = pipeline.central_deployments(self.version, [self.name])
        self.assertEqual(result, [dict(deploymentId='id', deploymentState='VALIDATED', files={self.name: self.digest})])


    def deployment(self, identifier, state, artifact=None):
        return dict(deploymentId=identifier, deploymentName='bundle', namespace=pipeline.GROUP,
                    deploymentState=state, createTimestamp='2026-11-30T10:00:00Z',
                    updateTimestamp='2026-11-30T10:00:00Z', deploymentComponents=[] if artifact is None else [
                        dict(purl=f'pkg:maven/{pipeline.GROUP}/{artifact}@{self.version}',
                             name=f'{artifact}-{self.version}.pom',
                             path=f'io/github/project-minigraf/{artifact}/{self.version}/', errors=[], warnings=[])])

    def recognize(self, snapshots, downloads=None):
        from urllib.error import HTTPError
        from urllib.parse import parse_qs, urlparse
        self.reads, self.sleeps = [], []
        snapshots = iter(snapshots)
        pages = None
        def response(request, **kwargs):
            nonlocal pages
            self.assertEqual(request.get_method(), 'GET')
            url = urlparse(request.full_url)
            self.reads.append(url.path)
            if '/download/' in url.path:
                return io.BytesIO(downloads[url.path])
            query = parse_qs(url.query)
            self.assertEqual(query['namespace'], ['io.github.project-minigraf'])
            page = int(query['page'][0])
            if page == 0:
                pages = next(snapshots)
            if isinstance(pages, int):
                raise HTTPError(request.full_url, pages, 'fixture error', {}, None)
            if isinstance(pages, bytes):
                return io.BytesIO(pages)
            return io.BytesIO(json.dumps(dict(page=page, pageSize=100, pageCount=len(pages),
                                             totalResultCount=sum(map(len, pages)), deployments=pages[page])).encode())
        with patch.dict(os.environ, CENTRAL_TOKEN_USERNAME='user', CENTRAL_TOKEN_PASSWORD='password'), \
                patch('urllib.request.urlopen', side_effect=response), patch('time.sleep', side_effect=self.sleeps.append):
            deployments = pipeline.central_deployments(self.version, [self.name])
            return pipeline.central_decision({self.name: self.digest}, {}, deployments), deployments

    def download(self, identifier, data=b'original'):
        return {f'/api/v1/publisher/deployment/{identifier}/download/{pipeline.GROUP_PATH}/{self.version}/{self.name}': data}

    def test_waits_until_own_deployment_is_identified_without_resubmission(self):
        pending = self.deployment('own', 'PENDING')
        validating = self.deployment('own', 'VALIDATING')
        own = self.deployment('own', 'PUBLISHING', 'minigraf-jvm')
        result = self.recognize([[[pending]], [[validating]], [[], [own]]], self.download('own'))
        self.assertEqual(result, ('existing', [dict(deploymentId='own', deploymentState='PUBLISHING',
                                                  files={self.name: self.digest})]))
        self.assertEqual(self.sleeps, [15, 15])

    def test_ignores_other_artifact_only_after_identification(self):
        for state in ['PENDING', 'VALIDATING', 'FAILED', 'PUBLISHED']:
            with self.subTest(state=state):
                pending = self.deployment('sibling', 'VALIDATING')
                sibling = self.deployment('sibling', state, 'minigraf-android')
                self.assertEqual(self.recognize([[[pending]], [[sibling]]]), ('upload', []))
                self.assertEqual(self.sleeps, [15])

    def test_unknown_deployment_bound_names_every_unresolved_id(self):
        unknown = [self.deployment('first', 'PENDING'), self.deployment('second', 'VALIDATING')]
        with self.assertRaisesRegex(ReleaseError, 'recovery-conflict:.*first.*second.*20'):
            self.recognize([[unknown]] * 20)
        self.assertEqual(self.sleeps, [15] * 19)

    def test_disappearing_unknown_is_not_absence(self):
        pending = self.deployment('missing', 'PENDING')
        with self.assertRaisesRegex(ReleaseError, 'recovery-conflict:.*missing.*20'):
            self.recognize([[[pending]]] + [[[]]] * 19)
        self.assertEqual(self.sleeps, [15] * 19)

    def test_identified_matching_deployment_survives_later_list_omission(self):
        own = self.deployment('own', 'VALIDATED', 'minigraf-jvm')
        pending = self.deployment('sibling', 'PENDING')
        sibling = self.deployment('sibling', 'VALIDATED', 'minigraf-android')
        result = self.recognize([[[own, pending]], [[sibling]]], self.download('own'))
        self.assertEqual(result, ('existing', [dict(deploymentId='own', deploymentState='VALIDATED',
                                                  files={self.name: self.digest})]))

    def test_all_matching_deployments_survive_polling(self):
        first = self.deployment('first', 'VALIDATED', 'minigraf-jvm')
        pending = self.deployment('second', 'VALIDATING')
        second = self.deployment('second', 'PUBLISHED', 'minigraf-jvm')
        downloads = self.download('first') | self.download('second')
        result = self.recognize([[[first], [pending]], [[second]]], downloads)
        self.assertEqual(result, ('existing', [
            dict(deploymentId='first', deploymentState='VALIDATED', files={self.name: self.digest}),
            dict(deploymentId='second', deploymentState='PUBLISHED', files={self.name: self.digest})]))
        with self.assertRaisesRegex(ReleaseError, 'first.*differs from tested files'):
            self.recognize([[[first], [pending]], [[second]]], downloads | self.download('first', b'changed'))

    def test_identified_other_version_is_ignored(self):
        other = self.deployment('older', 'FAILED', 'minigraf-jvm')
        other['deploymentComponents'][0]['purl'] = 'pkg:maven/io.github.project-minigraf/minigraf-jvm@2.0.12'
        self.assertEqual(self.recognize([[[other]]]), ('upload', []))
        self.assertEqual(self.sleeps, [])

    def test_unindexed_terminal_state_is_not_absence(self):
        for state in ['FAILED', 'PUBLISHED']:
            with self.subTest(state=state), self.assertRaisesRegex(ReleaseError, 'recovery-conflict:.*unknown.*20'):
                self.recognize([[[self.deployment('unknown', state)]]] * 20)
            self.assertEqual(self.sleeps, [15] * 19)

    def test_failed_matching_attempt_names_id_before_downloading(self):
        failed = self.deployment('failed-attempt', 'FAILED', 'minigraf-jvm')
        for snapshots in [[[[failed]]], [[[self.deployment('failed-attempt', 'VALIDATING')]], [[failed]]]]:
            with self.subTest(snapshots=snapshots), self.assertRaisesRegex(ReleaseError, 'failed-attempt.*FAILED'):
                self.recognize(snapshots)

    def test_delayed_identity_still_checks_original_bytes(self):
        pending = self.deployment('conflict', 'PENDING')
        own = self.deployment('conflict', 'VALIDATED', 'minigraf-jvm')
        with self.assertRaisesRegex(ReleaseError, 'conflict.*differs from tested files'):
            self.recognize([[[pending]], [[own]]], self.download('conflict', b'changed'))

    def test_polling_errors_never_become_absence(self):
        pending = self.deployment('unknown', 'PENDING')
        for error in [401, 403, 404, 429, 500]:
            for prefix in [[], [[[pending]]]]:
                with self.subTest(error=error, prefix=prefix), self.assertRaisesRegex(ReleaseError, str(error)):
                    self.recognize(prefix + [error])
        with self.assertRaises(ValueError):
            self.recognize([[[pending]], b'invalid json'])


class Planning(unittest.TestCase):
    def setUp(self):
        self.env = dict(GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REPOSITORY='owner/repo',
                        GITHUB_WORKFLOW_REF='owner/repo/.github/workflows/release.yml@refs/heads/feature',
                        GITHUB_WORKFLOW_SHA='a' * 40, GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1')

    def test_invalid_version_fails_before_any_network_access(self):
        with patch('urllib.request.urlopen', side_effect=AssertionError('network called')):
            with self.assertRaisesRegex(release.ReleaseError, 'v4.0.0'):
                pipeline.plan_release({'inputs': {'version': 'v4.0.0'}}, self.env)

    def test_feature_branch_rehearsal_routes_alias_and_reports_existing_tag(self):
        responses = [dict(default_branch='main'), {'object': {'sha': 'c' * 40, 'type': 'commit'}},
                     {'object': {'sha': 'b' * 40}}]
        def response(request, **kwargs):
            return io.BytesIO(json.dumps(responses.pop(0)).encode())
        event = {'inputs': {'version': 'v3.0.0-alpha', 'rehearsal': 'true', 'source_alias': 'v3', 'candidate': 'd' * 40}}
        with patch('urllib.request.urlopen', side_effect=response):
            result = pipeline.plan_release(event, self.env)
        self.assertEqual((result['source_branch'], result['write_target'], result['production_decision'], result['resume']),
                         ('v3', 'v3', 'resume', False))
        self.assertEqual(result['source_sha'], 'b' * 40)

    def test_repository_dispatch_cannot_enable_rehearsal(self):
        event = {'client_payload': {'version': 'v3.0.0-alpha', 'rehearsal': True}}
        env = dict(self.env, GITHUB_EVENT_NAME='repository_dispatch')
        with patch('urllib.request.urlopen', return_value=io.BytesIO(b'{"default_branch":"main"}')):
            with self.assertRaisesRegex(release.ReleaseError, 'default workflow'):
                pipeline.plan_release(event, env)

    def test_recovery_conflict_retains_reporting_outputs(self):
        for tag_type in ['commit', 'tag']:
            with self.subTest(tag_type=tag_type), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / 'output'
                output.touch()
                env = dict(self.env, GITHUB_OUTPUT=str(output),
                           GITHUB_WORKFLOW_REF='owner/repo/.github/workflows/release.yml@refs/heads/main')
                responses = {
                    '/repos/owner/repo': {'default_branch': 'main'},
                    '/repos/owner/repo/git/ref/heads/main': {'object': {'sha': 'b' * 40}},
                    '/repos/owner/repo/git/ref/tags/v3.0.0-alpha': {'object': {'sha': 'c' * 40, 'type': tag_type}},
                    '/repos/owner/repo/git/tags/' + 'c' * 40: {'message': 'invalid pointer', 'object': {'type': 'commit'}},
                }
                def response(request, **kwargs):
                    from urllib.parse import urlparse
                    return io.BytesIO(json.dumps(responses[urlparse(request.full_url).path]).encode())
                with patch.dict(os.environ, env), patch('urllib.request.urlopen', side_effect=response):
                    with self.assertRaisesRegex(release.ReleaseError, 'recovery-conflict'):
                        pipeline.plan_release({'inputs': {'version': 'v3.0.0-alpha'}}, env)
                self.assertEqual(dict(line.split('=', 1) for line in output.read_text().splitlines()),
                                 {'tag': 'v3.0.0-alpha', 'semver': '3.0.0-alpha', 'rehearsal': 'false', 'resume': 'true'})

class FailureReporting(unittest.TestCase):
    def test_report_condition_only_covers_possible_publication(self):
        workflow = Path(__file__).with_name('workflows').joinpath('release.yml').read_text()
        report = workflow.split('\n  report:\n', 1)[1]
        condition = report.split('    if:', 1)[1].split('    runs-on:', 1)[0].strip()
        condition = condition.removeprefix('>').strip().replace('&&', ' and ').replace('||', ' or ')
        condition = re.sub(r'needs\.([\w-]+)\.(outputs\.[\w-]+|result)',
                           lambda m: 'values[' + repr(m[0]) + ']', condition)
        jobs = ['prepare', 'test', 'seal', 'tag', 'publish', 'verify-published']
        for rehearsal in ['true', 'false', '']:
            for resume in ['true', 'false', '']:
                for failed in [None, *jobs]:
                    with self.subTest(rehearsal=rehearsal, resume=resume, failed=failed):
                        values = {f'needs.{job}.result': 'failure' if job == failed else 'skipped' for job in jobs}
                        if failed != 'prepare':
                            values['needs.prepare.result'] = 'success'
                        values.update({'needs.prepare.outputs.rehearsal': rehearsal,
                                       'needs.prepare.outputs.resume': resume})
                        actual = eval(' '.join(condition.split()), {'__builtins__': {}},
                                      {'values': values, 'failure': lambda: failed is not None})
                        expected = (failed is not None and rehearsal == 'false'
                                    and (resume == 'true' or failed in ['publish', 'verify-published']))
                        self.assertEqual(actual, expected)

class EvidenceRecovery(unittest.TestCase):
    def fixture(self, files=None):
        from test_release import Recovery
        fixture = Recovery()
        fixture.setUp()
        files = files or {'one.jar': b'wheel'}
        identity = dict(fixture.identity, **release.version('v3.0.0-alpha'),
                        artifacts={name: hashlib.sha256(data).hexdigest() for name, data in files.items()})
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as out:
            out.writestr('release.json', json.dumps(identity))
            for name, data in files.items():
                out.writestr('dist/' + name, data)
        digest = hashlib.sha256(archive.getvalue()).hexdigest()
        pointer = {'identity': identity, 'artifact_id': 99, 'artifact_digest': digest, 'prepared_sha': 'c' * 40}
        artifact = dict(fixture.artifact, digest='sha256:' + digest)
        responses = {
            '/repos/owner/repo/actions/workflows/release.yml': {'id': 5},
            '/repos/owner/repo/actions/runs/123': fixture.run,
            '/repos/owner/repo/actions/artifacts/99': artifact,
            '/repos/owner/repo/actions/runs/123/attempts/1/jobs?per_page=100&page=1': {'jobs': fixture.jobs},
            '/repos/owner/repo/actions/artifacts/99/zip': archive.getvalue(),
        }
        return pointer, responses

    def test_restore_authenticates_then_checks_original_bytes(self):
        pointer, responses = self.fixture()
        def response(request, **kwargs):
            value = responses[request.full_url.removeprefix('https://api.github.com')]
            return io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response):
            root = Path(tmp)
            result = pipeline.restore(pointer, 'owner/repo', 'main', root)
            self.assertEqual(result, pointer['identity'])
            self.assertEqual((root / 'dist/one.jar').read_bytes(), b'wheel')

    def test_forged_run_never_downloads_or_restores_archive(self):
        pointer, responses = self.fixture()
        responses['/repos/owner/repo/actions/runs/123']['event'] = 'pull_request'
        del responses['/repos/owner/repo/actions/artifacts/99/zip']
        def response(request, **kwargs):
            return io.BytesIO(json.dumps(responses[request.full_url.removeprefix('https://api.github.com')]).encode())
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response):
            with self.assertRaisesRegex(release.ReleaseError, 'recovery-conflict'):
                pipeline.restore(pointer, 'owner/repo', 'main', Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_expired_unavailable_and_changed_originals_fail_closed(self):
        for change in ['expired', 'missing', 'changed']:
            pointer, responses = self.fixture()
            if change == 'expired':
                responses['/repos/owner/repo/actions/artifacts/99']['expired'] = True
            elif change == 'changed':
                responses['/repos/owner/repo/actions/artifacts/99/zip'] = b'changed'
            def response(request, **kwargs):
                path = request.full_url.removeprefix('https://api.github.com')
                if change == 'missing' and path.endswith('/zip'):
                    from urllib.error import HTTPError
                    raise HTTPError(request.full_url, 410, 'expired', {}, None)
                value = responses[path]
                return io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response):
                with self.assertRaisesRegex(release.ReleaseError, 'recovery-conflict'):
                    pipeline.restore(pointer, 'owner/repo', 'main', Path(tmp))

class PublicationRecovery(unittest.TestCase):
    def setUp(self):
        credentials = patch.dict(os.environ, CENTRAL_TOKEN_USERNAME='user', CENTRAL_TOKEN_PASSWORD='password')
        credentials.start()
        self.addCleanup(credentials.stop)

    def fixture(self, state='matching'):
        from urllib.error import HTTPError
        version = '3.0.0-alpha'
        files = {name: name.encode() for name in pipeline.publication_names(version)}
        pointer, responses = EvidenceRecovery().fixture(files)
        plan = dict(pointer['identity'], default_branch='main')
        responses['/repos/owner/repo/git/ref/tags/' + plan['tag']] = {
            'object': {'type': 'tag', 'sha': 'e' * 40}}
        responses['/repos/owner/repo/git/tags/' + 'e' * 40] = {
            'object': {'type': 'commit', 'sha': plan['prepared_sha']}, 'message': json.dumps(pointer)}
        if state == 'unauthenticated':
            responses['/repos/owner/repo/actions/runs/123']['event'] = 'pull_request'
        self.reads = []
        def response(request, **kwargs):
            self.assertEqual(request.get_method(), 'GET')
            url = request.full_url
            self.reads.append(url)
            if url.startswith('https://api.github.com'):
                value = responses[url.removeprefix('https://api.github.com')]
                return io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
            if url.startswith('https://central.sonatype.com/'):
                error = HTTPError(url, 503, 'Portal unavailable', {}, None)
                self.addCleanup(error.close)
                raise error
            base = f'https://repo.maven.apache.org/maven2/{pipeline.GROUP_PATH}/{version}/'
            self.assertTrue(url.startswith(base), url)
            name = url.removeprefix(base).removesuffix('.sha256')
            if state == 'missing' or state == 'partial' and name == next(iter(files)):
                error = HTTPError(url, 404, 'missing', {}, None)
                self.addCleanup(error.close)
                raise error
            data = b'conflict' if state == 'conflict' else files[name]
            return io.BytesIO(hashlib.sha256(data).hexdigest().encode() if url.endswith('.sha256') else data)
        return plan, response

    def test_exact_public_files_skip_unavailable_portal(self):
        plan, response = self.fixture()
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response), \
                patch('subprocess.run', side_effect=AssertionError('unexpected build or upload')):
            target = Path(tmp)
            self.assertEqual(pipeline.publication_files(plan, target), 'published')
            self.assertEqual(json.loads((target / 'publication.json').read_text()),
                             {'decision': 'published', 'deployments': []})
        self.assertEqual([url for url in self.reads if 'central.sonatype.com' in url], [])

    def test_public_digest_conflict_fails_before_portal_lookup(self):
        plan, response = self.fixture('conflict')
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response), \
                patch('subprocess.run', side_effect=AssertionError('unexpected build or upload')):
            with self.assertRaisesRegex(ReleaseError, 'recovery-conflict.*minigraf-'):
                pipeline.publication_files(plan, Path(tmp))
            self.assertFalse((Path(tmp) / 'publication.json').exists())
        self.assertEqual([url for url in self.reads if 'central.sonatype.com' in url], [])

    def test_exact_public_files_still_require_authenticated_originals(self):
        plan, response = self.fixture('unauthenticated')
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response):
            with self.assertRaisesRegex(ReleaseError, 'recovery-conflict'):
                pipeline.publication_files(plan, Path(tmp))
        self.assertEqual([url for url in self.reads if not url.startswith('https://api.github.com')], [])

    def test_missing_or_partial_publication_still_requires_portal(self):
        for state in ['missing', 'partial']:
            with self.subTest(state=state):
                plan, response = self.fixture(state)
                with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response):
                    with self.assertRaisesRegex(ReleaseError, '503'):
                        pipeline.publication_files(plan, Path(tmp))

    def test_published_plan_skips_later_workflow_build_and_upload_steps(self):
        import sys
        plan, response = self.fixture()
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response), \
                patch('subprocess.run', side_effect=AssertionError('unexpected build or upload')):
            root = Path(tmp)
            storage.write_json(root / 'prepared/plan.json', plan)
            with patch.dict(os.environ, GITHUB_OUTPUT=str(root / 'output')), patch.object(sys, 'argv', [
                    'java_release.py', '--prepared', str(root / 'prepared'), '--evidence', str(root / 'evidence'), 'publish-plan']):
                pipeline.main()
            self.assertEqual((root / 'output').read_text(), 'upload=false\n')
            workflow = Path(__file__).with_name('workflows').joinpath('release.yml').read_text()
            publish = workflow.split('\n  publish:\n', 1)[1].split('\n  verify-published:', 1)[0]
            after_plan = publish.split('run: python W/.github/java_release.py publish-plan', 1)[1]
            enabled = []
            for step in re.split(r'^      - ', after_plan, flags=re.MULTILINE)[1:]:
                condition = re.search(r'^\s*if: (.+)$', step, re.MULTILINE)
                if condition is None or eval(condition[1].replace('steps.reconcile.outputs.upload', repr('false')), {'__builtins__': {}}):
                    enabled.append(step.splitlines()[0])
            self.assertEqual(enabled, [])
        self.assertEqual([url for url in self.reads if 'central.sonatype.com' in url], [])


class CargoResolution(unittest.TestCase):
    def test_unplanned_guard_accepts_both_source_lines(self):
        from test_release import lock_fixture, graph_fixture
        sha = '38b10383d6c94c1ae39091ef34e75f68d3d8c76f'
        git_source = f'git+{pipeline.SETTINGS["core_url"]}?rev={sha}#{sha}'
        cases = [
            ('"2.0.12"', '2.0.12', release.CRATES_IO, 'registry'),
            ('{version = "2.0.12"}', '2.0.13', release.CRATES_IO, 'registry'),
            (f'{{git = "{pipeline.SETTINGS["core_url"]}", rev = "{sha}"}}', '2.0.5', git_source, 'candidate'),
        ]
        for declaration, version, source, kind in cases:
            with self.subTest(declaration=declaration), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'Cargo.toml').write_text('[dependencies]\nminigraf = ' + declaration + '\n')
                (root / 'Cargo.lock').write_text(lock_fixture(version, source))
                graph = graph_fixture()
                graph['packages'][0].update(version=version, source=source)
                with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(graph))):
                    result = pipeline.check_source(root, 'x86_64-unknown-linux-gnu')
                self.assertEqual(result, dict(version=version, source=source, kind=kind, features=['default'],
                                              **({'git_sha': sha} if kind == 'candidate' else {'checksum': 'a' * 64})))

    def test_unplanned_guard_rejects_wrong_sources_and_inexact_git(self):
        from test_release import lock_fixture, graph_fixture
        sha = 'b' * 40
        url = pipeline.SETTINGS['core_url']
        cases = [
            ('"2.0.12"', f'git+{url}?rev={sha}#{sha}'),
            ('{version = "2.0.12", path = "../core"}', None),
            ('{version = "2.0.12", registry = "private"}', release.CRATES_IO),
            (f'{{git = "{url}", rev = "{sha}"}}', f'git+{url}?rev={sha}#' + 'c' * 40),
            (f'{{git = "{url}", branch = "v3"}}', f'git+{url}?branch=v3#{sha}'),
            (f'{{git = "{url}", rev = "bbbbbbb"}}', f'git+{url}?rev=bbbbbbb#{sha}'),
        ]
        for declaration, source in cases:
            with self.subTest(declaration=declaration), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'Cargo.toml').write_text('[dependencies]\nminigraf = ' + declaration + '\n')
                lock = lock_fixture('2.0.12', source or release.CRATES_IO)
                if source is None:
                    lock = lock.replace(f'source = "{release.CRATES_IO}"\n', '')
                (root / 'Cargo.lock').write_text(lock)
                graph = graph_fixture()
                graph['packages'][0].update(version='2.0.12', source=source)
                with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(graph))):
                    with self.assertRaisesRegex(release.ReleaseError, 'minigraf'):
                        pipeline.check_source(root, 'x86_64-unknown-linux-gnu')

    def test_release_plan_still_requires_exact_registry_declaration(self):
        from test_release import lock_fixture, graph_fixture
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'Cargo.toml').write_text('[dependencies]\nminigraf = "3.0.0-alpha"\n')
            (root / 'Cargo.lock').write_text(lock_fixture())
            for rehearsal in [False, True]:
                with self.subTest(rehearsal=rehearsal):
                    with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(graph_fixture()))):
                        with self.assertRaisesRegex(release.ReleaseError, 'exactly crates.io'):
                            pipeline.check_source(root, 'x86_64-unknown-linux-gnu',
                                                  {'semver': '3.0.0-alpha', 'candidate': '', 'rehearsal': rehearsal})

    def test_graph_uses_locked_target_filtered_metadata(self):
        from test_release import lock_fixture, graph_fixture
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'Cargo.toml').write_text('[dependencies]\nminigraf = "=3.0.0-alpha"\n')
            (root / 'Cargo.lock').write_text(lock_fixture())
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args, 0, json.dumps(graph_fixture()))
            with patch('subprocess.run', side_effect=run):
                result = pipeline.check_source(root, 'x86_64-unknown-linux-gnu', {'semver': '3.0.0-alpha', 'candidate': ''})
            self.assertEqual(calls, [['cargo', 'metadata', '--locked', '--format-version', '1',
                                     '--filter-platform', 'x86_64-unknown-linux-gnu']])
            self.assertEqual(result['features'], ['default'])

    def test_registry_wait_requires_exact_unyanked_sparse_index_entry(self):
        bodies = [b'{"vers":"3.0.0-alpha2","yanked":false}\n',
                  b'{"vers":"3.0.0-alpha","yanked":true}\n',
                  b'{"vers":"3.0.0-alpha","yanked":false}\n']
        sleeps = []
        with patch('urllib.request.urlopen', side_effect=lambda *a, **k: io.BytesIO(bodies.pop(0))), patch('time.sleep', side_effect=sleeps.append):
            pipeline.wait_registry('3.0.0-alpha', attempts=3)
        self.assertEqual(sleeps, [15, 15])
        with patch('urllib.request.urlopen', return_value=io.BytesIO(b'{"vers":"3.0.0-alpha","yanked":true}\n')):
            with self.assertRaisesRegex(release.ReleaseError, '3.0.0-alpha'):
                pipeline.wait_registry('3.0.0-alpha', attempts=1)

class JavaBuild(unittest.TestCase):
    def test_locked_command_rejects_indirect_lock_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'Cargo.lock').write_text('lock')
            def run(args, **kwargs):
                (root / 'Cargo.lock').write_text('changed')
                return subprocess.CompletedProcess(args, 0, '')
            with patch('subprocess.run', side_effect=run), self.assertRaisesRegex(ReleaseError, 'Cargo.lock'):
                pipeline.locked_command(root, ['cargo', 'test', '--locked'])

    def test_jar_checks_exact_namespace_natives_version_coordinates_and_jna(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            version = '0.0.0-ci'
            base = 'minigraf-jvm-' + version
            pom = '<project><groupId>io.github.project-minigraf</groupId><artifactId>minigraf-jvm</artifactId><version>0.0.0-ci</version><dependencies><dependency><groupId>net.java.dev.jna</groupId><artifactId>jna</artifactId><version>5.14.0</version><scope>runtime</scope></dependency></dependencies></project>'
            (root / (base + '.pom')).write_text(pom)
            (root / (base + '.module')).write_text('{}')
            for suffix in ['-sources.jar', '-javadoc.jar']:
                (root / (base + suffix)).write_bytes(b'zip')
            path = root / (base + '.jar')
            def jar(namespace, missing=False, manifest=None):
                with zipfile.ZipFile(path, 'w') as z:
                    z.writestr(namespace + '/MiniGrafDb.class', '')
                    if manifest is None:
                        manifest = 'Manifest-Version: 1.0\r\n' + ('Implementation-Version: 0.0.0-ci\r\n' if namespace == 'io/github/project_minigraf/minigraf' else '')
                    z.writestr('META-INF/MANIFEST.MF', manifest)
                    for target, name in pipeline.NATIVES.items():
                        if not missing or target != 'x86_64-unknown-linux-musl':
                            z.writestr('natives/' + name, target)
            for ns in ['uniffi/minigraf_ffi','io/github/project_minigraf/minigraf']:
                jar(ns)
                pipeline.check_jar(root, version, ns)
                with self.assertRaisesRegex(ReleaseError, 'namespace'):
                    pipeline.check_jar(root, version, 'wrong')
                for manifest in ['Implementation-Version: wrong\n', 'Implementation-Version: 0.0.0-ci\nImplementation-Version: wrong\n'] + (['Manifest-Version: 1.0\n'] if ns == 'io/github/project_minigraf/minigraf' else []):
                    jar(ns, manifest=manifest)
                    with self.assertRaisesRegex(ReleaseError, 'Implementation-Version'):
                        pipeline.check_jar(root, version, ns)
                jar(ns, True)
                with self.assertRaisesRegex(ReleaseError, 'natives'):
                    pipeline.check_jar(root, version, ns)
            jar('uniffi/minigraf_ffi')
            (root / (base + '.pom')).write_text(pom.replace('5.14.0','5.13.0'))
            with self.assertRaisesRegex(ReleaseError, 'JNA'):
                pipeline.check_jar(root, version, 'uniffi/minigraf_ffi')

class JavaRouting(unittest.TestCase):
    def test_stale_main_is_never_a_java_v2_source(self):
        env = dict(GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REPOSITORY='owner/repo',
                   GITHUB_WORKFLOW_REF='owner/repo/.github/workflows/release.yml@refs/heads/feature',
                   GITHUB_WORKFLOW_SHA='a'*40, GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1')
        with patch('urllib.request.urlopen', return_value=io.BytesIO(b'{"default_branch":"main"}')):
            with self.assertRaisesRegex(ReleaseError, 'v2.x'):
                pipeline.plan_release({'inputs': {'version':'v2.0.12','rehearsal':'true','source_alias':'main'}}, env)

    def test_existing_registry_files_without_tag_fail_before_prepare(self):
        from urllib.error import HTTPError
        env = dict(GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REPOSITORY='owner/repo',
                   GITHUB_WORKFLOW_REF='owner/repo/.github/workflows/release.yml@refs/heads/main',
                   GITHUB_WORKFLOW_SHA='a'*40, GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1')
        def response(request, **kwargs):
            url=request.full_url
            if '/git/ref/tags/' in url:
                raise HTTPError(url,404,'',{},None)
            if '/git/ref/heads/' in url:
                return io.BytesIO(json.dumps({'object':{'sha':'b'*40}}).encode())
            if url.endswith('/repos/owner/repo'):
                return io.BytesIO(b'{"default_branch":"main"}')
            return io.BytesIO(b'existing' if not url.endswith('.sha256') else hashlib.sha256(b'existing').hexdigest().encode())
        with patch('urllib.request.urlopen',side_effect=response), self.assertRaisesRegex(ReleaseError,'without original'):
            pipeline.plan_release({'inputs':{'version':'v3.0.0-alpha'}},env)

class MavenEvidence(unittest.TestCase):
    def test_seal_requires_six_consumers_and_all_eight_build_graphs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); dist=root/'dist'; receipts=root/'receipts'
            dist.mkdir(); receipts.mkdir()
            plan=dict(release.version('v3.0.0-alpha'), prepared_sha='c'*40,
                      dependency={'kind':'registry','version':'3.0.0-alpha','features':['default']})
            for name in pipeline.publication_names('3.0.0-alpha'):
                (dist/name).write_bytes(name.encode())
            artifacts=pipeline.artifact_digests(dist)
            for leg in pipeline.SETTINGS['platforms']:
                storage.write_json(receipts/f'consumer-{leg}.json',dict(leg=leg,result='success',mode='local',version='3.0.0-alpha',prepared_sha='c'*40,artifacts=artifacts))
            for leg in [*pipeline.NATIVES,'jar']:
                storage.write_json(receipts/f'provenance-{leg}.json',dict(prepared_sha='c'*40,dependency=plan['dependency']))
            result=pipeline.seal(plan,dist,receipts)
            self.assertEqual(result['consumers'],dict.fromkeys(['linux-x86_64','linux-aarch64','macos','windows-x86_64','windows-aarch64','alpine'],'success'))
            self.assertEqual(result['artifacts'],artifacts)
            for path in list(receipts.glob('*.json')):
                before=path.read_bytes(); path.unlink()
                with self.subTest(path=path.name), self.assertRaisesRegex(ReleaseError,'evidence|provenance'):
                    pipeline.seal(plan,dist,receipts)
                path.write_bytes(before)

    def test_rehearsal_cannot_enter_publication_or_tagging(self):
        with patch('urllib.request.urlopen',side_effect=AssertionError('network access')):
            for action in [pipeline.publication_files,pipeline.tag_release]:
                with self.assertRaisesRegex(ReleaseError,'rehearsal'):
                    action({'rehearsal':True},Path('unused'))

    def test_consumer_rejects_selected_beta_before_tests_and_records_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'Cargo.lock').write_text('lock')
            calls=[]
            def run(args,**kwargs):
                calls.append(args)
                if args[0]=='git': return subprocess.CompletedProcess(args,0,'c'*40)
                return subprocess.CompletedProcess(args,0,'MINIGRAF_RESOLVED=3.0.0-beta\nJNA_RESOLVED=5.14.0')
            with patch('subprocess.run',side_effect=run), self.assertRaisesRegex(ReleaseError,'3.0.0-alpha.*3.0.0-beta'):
                pipeline.consumer(root,'registry',root/'dist','3.0.0-alpha','linux',root/'receipt.json')
            self.assertEqual(len(calls),2)
            self.assertEqual(json.loads((root/'receipt.json').read_text()),dict(leg='linux',result='failure',prepared_sha='c'*40,version='3.0.0-alpha',mode='registry',artifacts={}))

class JavaTestSequence(unittest.TestCase):
    def test_local_native_copy_finishes_before_test_task_graph(self):
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'Cargo.lock').write_text('lock')
            contract=root/'consumer-test/src/test/kotlin/QuickstartTest.kt'
            contract.parent.mkdir(parents=True)
            contract.write_text('import uniffi.minigraf_ffi.MiniGrafDb')
            calls=[]
            def run(args,**kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args,0,'host: x86_64-unknown-linux-gnu')
            with patch.object(sys,'argv',['java_release.py','--source',str(root),'java-test']), patch('subprocess.run',side_effect=run):
                pipeline.main()
            gradle_tasks=[args[args.index('-p')+2:] for args in calls if '-p' in args]
            self.assertEqual(gradle_tasks,[['generateKotlinBindings','copyLocalNative'],['test']])



class CrossPlatformExecution(unittest.TestCase):
    def test_windows_commands_use_the_path_selected_executable(self):
        import sys
        for tool in ['python', 'python3', 'bash', 'npm', 'npx', 'cargo', 'rustc', 'git', 'gh', 'maturin']:
            resolved = 'C:/selected tools/' + tool + ('.cmd' if tool in {'npm', 'npx'} else '.exe')
            def spawn(args, **kwargs):
                if args[0] != resolved:
                    raise FileNotFoundError('Windows selected an application-directory or System32 executable')
                return subprocess.CompletedProcess(args, 0, 'selected PATH tool\n')
            with self.subTest(tool=tool), patch.object(sys, 'platform', 'win32'), \
                    patch('shutil.which', return_value=resolved), patch('subprocess.run', side_effect=spawn):
                self.assertEqual(pipeline.command([tool, '--version'], capture=True), 'selected PATH tool')

    def test_missing_windows_tool_fails_before_spawning(self):
        import sys
        with patch.object(sys, 'platform', 'win32'), patch('shutil.which', return_value=None), \
                patch('subprocess.run', side_effect=AssertionError('must not spawn')):
            with self.assertRaisesRegex(pipeline.ReleaseError, 'missing-tool'):
                pipeline.command(['missing-tool'])

    def test_materialize_accepts_git_crlf_but_rejects_content_changes(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, prepared = root / 'source', root / 'prepared'
            source.mkdir()
            prepared.mkdir()
            text = b'version = 4\n[[package]]\nname = "minigraf"\n'
            plan = dict(prepared_sha='c' * 40, lock_digest=hashlib.sha256(text).hexdigest())
            (prepared / 'plan.json').write_text(json.dumps(plan))
            def spawn(args, **kwargs):
                return subprocess.CompletedProcess(args, 0, 'c' * 40)
            with patch('subprocess.run', side_effect=spawn):
                (source / 'Cargo.lock').write_bytes(text.replace(b'\n', b'\r\n'))
                pipeline.materialize(source, prepared)
                for changed in [text.replace(b'minigraf', b'other'), text + b'\n', text.replace(b'\n', b'\r')]:
                    (source / 'Cargo.lock').write_bytes(changed)
                    with self.assertRaisesRegex(pipeline.ReleaseError, 'Cargo.lock'):
                        pipeline.materialize(source, prepared)


if __name__ == '__main__':
    unittest.main()


class BenchmarkPlatforms(unittest.TestCase):
    def test_benchmarks_require_glibc_x86_64_but_native_tests_always_run(self):
        import sys
        for target, system, machine, musl, supported in [
                ('x86_64-unknown-linux-gnu', 'Linux', 'x86_64', False, True),
                ('x86_64-unknown-linux-musl', 'Linux', 'x86_64', True, False),
                ('aarch64-unknown-linux-gnu', 'Linux', 'aarch64', False, False),
                ('aarch64-apple-darwin', 'Darwin', 'arm64', False, False),
                ('x86_64-pc-windows-msvc', 'Windows', 'AMD64', False, False),
                ('x86_64-unknown-linux-gnu', 'Linux', 'x86_64', True, False),
                ('x86_64-unknown-linux-musl', 'Linux', 'x86_64', False, True)]:
            with self.subTest(target=target), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'Cargo.lock').write_text('lock')
                contract = root / 'consumer-test/src/test/kotlin/QuickstartTest.kt'
                contract.parent.mkdir(parents=True)
                contract.write_text('import uniffi.minigraf_ffi.MiniGrafDb')
                (root / 'bench').mkdir()
                (root / 'bench/nightly.sh').touch()
                native = root / 'java/src/main/resources/natives/linux-musl/x86_64/libminigraf_ffi.so'
                native.parent.mkdir(parents=True)
                native.touch()
                calls = []
                def spawn(args, **kwargs):
                    calls.append(args)
                    return subprocess.CompletedProcess(args, 0, 'host: ' + target)
                with patch.object(sys, 'argv', ['java_release.py', '--source', str(root), 'java-test']), \
                        patch('subprocess.run', side_effect=spawn), \
                        patch('platform.uname', return_value=SimpleNamespace(system=system, machine=machine)), \
                        patch.object(Path, 'glob', return_value=[Path('/lib/ld-musl-x86_64.so.1')] if musl else []):
                    pipeline.main()
                tasks = [(args[args.index('-p') + 1], args[args.index('-p') + 2:]) for args in calls if '-p' in args]
                expected = [('java', ['generateKotlinBindings', 'copyLocalNative']), ('java', ['test'])]
                if supported:
                    expected += [('java', ['jar']), ('bench/manual', ['test'])]
                self.assertEqual(tasks, expected)
                self.assertEqual([args for args in calls if 'unittest' in args],
                                 [[sys.executable, '-I', '-m', 'unittest', 'discover', '-s', 'bench/tests', '-v']]
                                 if supported else [])


class CheckoutEol(unittest.TestCase):
    def test_workflow_checkout_ignores_runner_git_eol_settings(self):
        import os
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'gitconfig'
            config.write_text('[core]\n    autocrlf = true\n    eol = crlf\n')
            for name in ['ci', 'package', 'release', 'verify-published']:
                text = (repo / f'.github/workflows/{name}.yml').read_text()
                match = re.search(r'^env:\n((?:  .*\n|\n)*)', text, re.MULTILINE)
                settings = dict(line.strip().split(': ', 1) for line in match[1].splitlines()
                                if line.strip().startswith('GIT_CONFIG_')) if match else {}
                env = dict(os.environ, GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM='1',
                           **{key: value.strip("'\"") for key, value in settings.items()})
                for file in ['Cargo.lock', 'README.md', 'consumer-test/run.sh']:
                    with self.subTest(workflow=name, file=file):
                        blob = subprocess.check_output(['git', 'cat-file', 'blob', 'HEAD:' + file], cwd=repo)
                        checkout = subprocess.check_output(['git', 'cat-file', '--filters', 'HEAD:' + file], cwd=repo, env=env)
                        self.assertEqual(checkout, blob)
