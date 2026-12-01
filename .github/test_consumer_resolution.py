import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zipfile


class ConsumerResolution(unittest.TestCase):
    def test_consumer_rejects_a_requested_version_resolved_to_another(self):
        source = Path(__file__).resolve().parents[1]
        binding = 'android' if (source / 'android').is_dir() else 'java'
        artifact = 'minigraf-android' if binding == 'android' else 'minigraf-jvm'
        configuration = 'debugRuntimeClasspath' if binding == 'android' else 'runtimeClasspath'
        task = 'connectedDebugAndroidTest' if binding == 'android' else 'test'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            consumer = root / 'consumer-test'
            consumer.mkdir()
            for name in ['run.sh', 'resolved-version.gradle']:
                if (source / 'consumer-test' / name).exists():
                    shutil.copyfile(source / 'consumer-test' / name, consumer / name)
            shutil.copytree(source / binding / 'gradle', root / binding / 'gradle')
            shutil.copyfile(source / binding / 'gradlew', root / binding / 'gradlew')
            (root / binding / 'gradlew').chmod(0o755)
            (consumer / 'settings.gradle').write_text("rootProject.name = 'consumer-fixture'\n")
            repo = root / 'm2'
            for name, version, group in [(artifact, '2.0.12', 'io.github.project-minigraf'),
                                          (artifact, '2.0.13', 'io.github.project-minigraf'),
                                          ('jna', '5.14.0', 'net.java.dev.jna')]:
                dest = repo / group.replace('.', '/') / name / version
                dest.mkdir(parents=True)
                (dest / f'{name}-{version}.pom').write_text(f'<project><modelVersion>4.0.0</modelVersion><groupId>{group}</groupId><artifactId>{name}</artifactId><version>{version}</version></project>')
                with zipfile.ZipFile(dest / f'{name}-{version}.jar', 'w'):
                    pass
            for selected, jna, success in [('2.0.13', True, False), ('2.0.12', False, False), ('2.0.12', True, True)]:
                with self.subTest(selected=selected, jna=jna):
                    (consumer / 'consumer-ran').unlink(missing_ok=True)
                    build = f'''configurations {{ implementation; {configuration} {{ extendsFrom implementation; canBeResolved = true }} }}
repositories {{ maven {{ url = uri('{repo.as_posix()}') }} }}
dependencies {{ implementation 'io.github.project-minigraf:{artifact}:2.0.12'
{ "implementation 'net.java.dev.jna:jna:5.14.0'" if jna else '' }
}}
configurations.all {{ resolutionStrategy.force 'io.github.project-minigraf:{artifact}:{selected}' }}
'''
                    build += f"tasks.register('{task}') {{ doLast {{ file('consumer-ran').text = 'yes' }} }}\n"
                    (consumer / 'build.gradle').write_text(build)
                    result = subprocess.run(['bash', str(consumer / 'run.sh'), 'local', str(repo), '2.0.12'],
                                            env=dict(os.environ, GRADLE_OPTS=os.environ.get('GRADLE_OPTS', '') + ' -Dorg.gradle.workers.max=2'), text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                    self.assertEqual(result.returncode == 0, success, result.stdout)
                    self.assertEqual((consumer / 'consumer-ran').exists(), success, result.stdout)
                    if selected != '2.0.12':
                        self.assertIn('2.0.13', result.stdout)
                        self.assertIn('2.0.12', result.stdout)


if __name__ == '__main__':
    unittest.main()
