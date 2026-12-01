"""Exercise the Gradle boundary without a publishing endpoint."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

import java_release as pipeline


class GradleBoundary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.wrapper = Path(__file__).resolve().parents[1] / 'java/gradlew'
        (self.root / 'settings.gradle').write_text("rootProject.name = 'release-fixture'\n")

    def gradle(self, task, env=None):
        return subprocess.run(['bash', str(self.wrapper), '--no-daemon', '--offline', '--max-workers=2',
                               '-I', str(pipeline.INIT), '-p', str(self.root), task],
                              env=dict(os.environ, **(env or {})), text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def test_actual_resolution_rejects_alpha_selected_as_beta(self):
        repo = self.root / 'm2'
        for artifact, version, group in [('minigraf-jvm', '3.0.0-alpha', 'io.github.project-minigraf'),
                                          ('minigraf-jvm', '3.0.0-beta', 'io.github.project-minigraf'),
                                          ('jna', '5.14.0', 'net.java.dev.jna')]:
            dest = repo / group.replace('.', '/') / artifact / version
            dest.mkdir(parents=True)
            (dest / f'{artifact}-{version}.pom').write_text(f'<project><modelVersion>4.0.0</modelVersion><groupId>{group}</groupId><artifactId>{artifact}</artifactId><version>{version}</version></project>')
            with zipfile.ZipFile(dest / f'{artifact}-{version}.jar', 'w'):
                pass
        (self.root / 'build.gradle').write_text('''plugins { id 'java' }
repositories { maven { url = uri('m2') } }
dependencies {
    implementation 'io.github.project-minigraf:minigraf-jvm:3.0.0-alpha'
    implementation 'net.java.dev.jna:jna:5.14.0'
}
configurations.all { resolutionStrategy.force 'io.github.project-minigraf:minigraf-jvm:3.0.0-beta' }
''')
        result = self.gradle('releaseRuntimeVersions')
        self.assertEqual(result.returncode, 0, result.stdout)
        with self.assertRaisesRegex(pipeline.ReleaseError, '3.0.0-alpha.*3.0.0-beta'):
            pipeline.check_resolution(result.stdout, '3.0.0-alpha')
        pipeline.check_resolution(result.stdout, '3.0.0-beta')

    def test_final_bundle_guard_precedes_the_upload_action(self):
        build_src = self.root / 'buildSrc'
        definition = build_src / 'src/main/groovy/nmcp/NmcpPublishTask.groovy'
        definition.parent.mkdir(parents=True)
        (build_src / 'build.gradle').write_text("plugins { id 'groovy' }\ndependencies { implementation gradleApi(); implementation localGroovy() }\n")
        definition.write_text('''package nmcp
import org.gradle.api.DefaultTask
import org.gradle.api.file.RegularFileProperty
import org.gradle.api.tasks.InputFile
import org.gradle.api.tasks.TaskAction
abstract class NmcpPublishTask extends DefaultTask {
    @InputFile abstract RegularFileProperty getInputFile()
    @TaskAction void upload() { project.file('uploaded').text = 'yes' }
}
''')
        (self.root / 'build.gradle').write_text("tasks.register('uploadProbe', nmcp.NmcpPublishTask) { inputFile.set(file('bundle.zip')) }\n")
        identity = self.root / 'identity.json'
        identity.write_text(json.dumps({'artifacts': {'one.jar': hashlib.sha256(b'original').hexdigest()}}))
        for content, success in [(b'changed', False), (b'original', True)]:
            with zipfile.ZipFile(self.root / 'bundle.zip', 'w') as archive:
                archive.writestr('group/artifact/3.0.0-alpha/one.jar', content)
                archive.writestr('group/artifact/3.0.0-alpha/one.jar.asc', b'signature')
            result = self.gradle('uploadProbe', {'TESTED_RELEASE_IDENTITY': str(identity)})
            self.assertEqual(result.returncode == 0, success, result.stdout)
            self.assertEqual((self.root / 'uploaded').exists(), success, result.stdout)
            if not success:
                self.assertIn('recovery-conflict', result.stdout)
