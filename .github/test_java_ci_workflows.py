"""Offline contracts for the artifact handoffs in the Java CI workflows.

These checks deliberately inspect the repository's existing job/step layout;
they are not a YAML or GitHub expression interpreter.  A workflow format change
may need a corresponding test update, but needs no third-party YAML dependency.
"""

import fnmatch
from pathlib import Path
import re
import unittest


WORKFLOWS = Path(__file__).resolve().parent / 'workflows'
PREFIX = '${{ inputs.artifact-prefix }}'
SUFFIX = "${{ inputs.artifact-suffix || 'ci' }}"
TARGET = '${{ matrix.target }}'
CI_ONLY = "${{ inputs.artifact-suffix == '' }}"


def job(text, name):
    match = re.search(r'^  ' + re.escape(name) + r':\n(.*?)(?=^  [\w-]+:\n|\Z)',
                      text.split('\njobs:\n', 1)[1], re.MULTILINE | re.DOTALL)
    if match is None:
        raise AssertionError('missing workflow job: ' + name)
    return match[1]


def field(text, name, indent):
    values = re.findall(r'^' + ' ' * indent + re.escape(name) + r': (.+)$',
                        text, re.MULTILINE)
    if len(values) > 1:
        raise AssertionError('ambiguous workflow field: ' + name)
    return values[0] if values else None


def steps(text):
    return [part for part in re.split(r'(?m)(?=^      - )', text)
            if part.startswith('      - ')]


def action_steps(text, action):
    pattern = r'(?m)^(?:      - |        )uses: ' + re.escape(action) + r'@v4$'
    return [step for step in steps(text) if re.search(pattern, step)]


def select(items, name, value, indent=10):
    matches = [item for item in items if field(item, name, indent) == value]
    if len(matches) != 1:
        raise AssertionError(f'expected one {name}: {value}, found {len(matches)}')
    return matches[0]


def artifact_name(template, prefix='', suffix='', target='universal2'):
    # Only substitute the exact expressions asserted by the contract tests.
    result = template.replace(PREFIX, prefix).replace(SUFFIX, suffix or 'ci')
    result = result.replace(TARGET, target)
    if '${{' in result:
        raise AssertionError('unexpected artifact expression: ' + result)
    return result


class CiWorkflowWiring(unittest.TestCase):
    def setUp(self):
        self.ci = (WORKFLOWS / 'ci.yml').read_text(encoding='utf-8')
        self.package = (WORKFLOWS / 'package.yml').read_text(encoding='utf-8')
        self.release = (WORKFLOWS / 'release.yml').read_text(encoding='utf-8')

    def test_ci_and_package_never_select_artifacts_by_current_run_attempt(self):
        for name, text in [('ci', self.ci), ('package', self.package)]:
            with self.subTest(workflow=name):
                self.assertNotIn('github.run_attempt', text,
                                 'a partial retry must retain earlier successful artifacts')

    def test_all_four_package_uploads_have_stable_names_and_ci_only_overwrite(self):
        expected = {
            PREFIX + SUFFIX + '-native-' + TARGET,
            PREFIX + 'provenance-' + SUFFIX + '-' + TARGET,
            PREFIX + 'dist-jar-' + SUFFIX,
            PREFIX + 'provenance-' + SUFFIX + '-jar',
        }
        uploads = action_steps(self.package, 'actions/upload-artifact')
        self.assertEqual(len(uploads), 4)
        self.assertEqual({field(step, 'name', 10) for step in uploads}, expected)
        for step in uploads:
            with self.subTest(artifact=field(step, 'name', 10)):
                self.assertEqual(field(step, 'overwrite', 10), CI_ONLY)
                self.assertEqual(field(step, 'if-no-files-found', 10), 'error')

    def test_native_lookup_matches_each_prefix_and_keeps_artifacts_separate(self):
        native_name = PREFIX + SUFFIX + '-native-' + TARGET
        select(action_steps(job(self.package, 'natives'), 'actions/upload-artifact'),
               'name', native_name)
        pattern = PREFIX + SUFFIX + '-native-*'
        download = select(action_steps(job(self.package, 'jar'), 'actions/download-artifact'),
                          'pattern', pattern)
        self.assertEqual(field(download, 'github-token', 10), '${{ github.token }}')
        self.assertEqual(field(download, 'path', 10), 'natives-staging')
        self.assertEqual(field(download, 'merge-multiple', 10), 'false')
        targets = re.findall(r'^            target: (.+)$', job(self.package, 'natives'),
                             re.MULTILINE)
        self.assertEqual(len(set(targets)), 7)
        for prefix in ['', 'v2x-']:
            for suffix in ['', '4']:
                for target in targets:
                    with self.subTest(prefix=prefix, suffix=suffix, target=target):
                        self.assertTrue(fnmatch.fnmatchcase(
                            artifact_name(native_name, prefix, suffix, target),
                            artifact_name(pattern, prefix, suffix)))
                        self.assertFalse(fnmatch.fnmatchcase(
                            artifact_name(native_name, prefix, '5', target),
                            artifact_name(pattern, prefix, '4')))

    def test_jar_producer_matches_both_consumers_in_ci_and_explicit_suffix_mode(self):
        producer = PREFIX + 'dist-jar-' + SUFFIX
        select(action_steps(job(self.package, 'jar'), 'actions/upload-artifact'),
               'name', producer)
        for prefix, package_job, consumer_job in [('', 'package', 'consumer'),
                                                  ('v2x-', 'package-v2x', 'consumer-v2x')]:
            with self.subTest(prefix=prefix):
                caller = job(self.ci, package_job)
                self.assertEqual(field(caller, 'artifact-suffix', 6),
                                 "${{ inputs.artifact-suffix || '' }}")
                self.assertEqual(field(caller, 'artifact-prefix', 6) or '', prefix)
                consumer = job(self.ci, consumer_job)
                download = select(action_steps(consumer, 'actions/download-artifact'),
                                  'name', prefix + 'dist-jar-' + SUFFIX)
                self.assertEqual(field(download, 'github-token', 10), '${{ github.token }}')
                self.assertEqual(field(download, 'path', 10), 'dist')
                for suffix in ['', '4']:
                    self.assertEqual(artifact_name(producer, prefix, suffix),
                                     artifact_name(field(download, 'name', 10), suffix=suffix))
                receipt = prefix + 'consumer-' + SUFFIX + '-${{ matrix.name }}'
                uploads = action_steps(consumer, 'actions/upload-artifact')
                self.assertEqual([field(step, 'name', 10) for step in uploads], [receipt])

    def test_source_resolution_is_shared_by_packages_consumers_and_source_tests(self):
        sources = job(self.ci, 'sources')
        self.assertEqual(field(sources, 'source_sha', 6), '${{ steps.source.outputs.sha }}')
        self.assertEqual(field(sources, 'v2x_sha', 6), '${{ steps.v2x.outputs.sha }}')
        checkouts = action_steps(sources, 'actions/checkout')
        self.assertEqual(field(select(checkouts, 'path', 'source'), 'ref', 10),
                         '${{ inputs.ref || github.sha }}')
        self.assertEqual(field(select(checkouts, 'path', 'maintenance'), 'ref', 10), 'v2.x')
        self.assertIn('git -C source rev-parse HEAD', sources)
        self.assertIn('git -C maintenance rev-parse HEAD', sources)
        for package_job, consumer_job, output in [('package', 'consumer', 'source_sha'),
                                                  ('package-v2x', 'consumer-v2x', 'v2x_sha')]:
            ref = '${{ needs.sources.outputs.' + output + ' }}'
            with self.subTest(package=package_job):
                caller = job(self.ci, package_job)
                self.assertEqual(field(caller, 'needs', 4), 'sources')
                self.assertEqual(field(caller, 'ref', 6), ref)
                consumer = job(self.ci, consumer_job)
                self.assertEqual(field(consumer, 'needs', 4), '[sources, ' + package_job + ']')
                checkout = select(action_steps(consumer, 'actions/checkout'), 'path', 'source')
                self.assertEqual(field(checkout, 'ref', 10), ref)
        for name in ['rust-test', 'java-test', 'readme-sync']:
            with self.subTest(job=name):
                body = job(self.ci, name)
                self.assertEqual(field(body, 'needs', 4), 'sources')
                checkout = select(action_steps(body, 'actions/checkout'), 'path', 'source')
                self.assertEqual(field(checkout, 'ref', 10), '${{ needs.sources.outputs.source_sha }}')
        for name in ['natives', 'jar']:
            with self.subTest(package_job=name):
                checkout = select(action_steps(job(self.package, name), 'actions/checkout'),
                                  'path', 'source')
                self.assertEqual(field(checkout, 'ref', 10), '${{ inputs.ref }}')

    def test_ci_identity_is_uploaded_with_native_and_verification_is_enabled_only_for_ci(self):
        natives = job(self.package, 'natives')
        record = select(steps(natives), 'run', 'python W/.github/java_release.py ci-native', 8)
        self.assertEqual(field(record, 'if', 8), "inputs.artifact-suffix == ''")
        self.assertEqual(field(record, 'NATIVE_TARGET', 10), TARGET)
        self.assertEqual(field(record, 'VERSION', 10), '${{ inputs.version }}')
        self.assertEqual(field(record, 'ARTIFACT_PREFIX', 10), PREFIX + 'ci-')
        upload = select(action_steps(natives, 'actions/upload-artifact'),
                        'name', PREFIX + SUFFIX + '-native-' + TARGET)
        self.assertIn('            source/out/${{ matrix.lib-name }}\n', upload)
        self.assertIn("            ${{ inputs.artifact-suffix == '' && 'source/out/ci-native.json' || '' }}\n",
                      upload)
        assembly = select(steps(job(self.package, 'jar')), 'run',
                          'python W/.github/java_release.py assemble', 8)
        self.assertEqual(field(assembly, 'REUSE_CI_NATIVES', 10), CI_ONLY)
        self.assertEqual(field(assembly, 'ARTIFACT_PREFIX', 10), PREFIX + SUFFIX + '-')

    def test_prepared_release_keeps_preparation_suffix_and_fails_if_it_is_missing(self):
        release_test = job(self.release, 'test')
        self.assertEqual(field(release_test, 'uses', 4), './.github/workflows/ci.yml')
        self.assertEqual(field(release_test, 'artifact-suffix', 6),
                         '${{ needs.prepare.outputs.attempt }}')
        self.assertEqual(field(release_test, 'prepared-artifact', 6),
                         'prepared-${{ needs.prepare.outputs.attempt }}')
        self.assertEqual(field(job(self.ci, 'package'), 'prepared-artifact', 6),
                         "${{ inputs.prepared-artifact || '' }}")
        source_steps = steps(job(self.ci, 'sources'))
        guard = source_steps[0]
        self.assertEqual(field(guard, 'if', 8),
                         "inputs.prepared-artifact != '' && inputs.artifact-suffix == ''")
        self.assertIn('          exit 1\n', guard)
        sealed_jar = select(action_steps(job(self.release, 'seal'), 'actions/download-artifact'),
                            'name', 'dist-jar-${{ needs.prepare.outputs.attempt }}')
        self.assertEqual(field(sealed_jar, 'path', 10), 'dist')


if __name__ == '__main__':
    unittest.main()
