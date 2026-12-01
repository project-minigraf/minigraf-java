"""Exercise the wrapper's $0 handling at the Windows process boundary."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import java_release as pipeline


class WrapperPaths(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='java wrapper ')
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name)
        self.repo = Path(__file__).resolve().parents[1]
        shutil.copytree(self.repo / 'java/gradle', self.source / 'java/gradle')
        shutil.copy2(self.repo / 'java/gradlew', self.source / 'java/gradlew')
        (self.source / 'Cargo.lock').write_text('locked\n')
        self.log = self.source / 'java-calls.jsonl'
        java = self.source / 'jdk/bin/java'
        java.parent.mkdir(parents=True)
        java.write_text(f'#!{sys.executable}\n' + '''import json, os, pathlib, sys
args = sys.argv[1:]
classpath = pathlib.Path(args[args.index('-classpath') + 1])
if not classpath.is_file():
    sys.exit('Could not find or load main class org.gradle.wrapper.GradleWrapperMain')
with open(os.environ['WRAPPER_CALLS'], 'a') as stream:
    stream.write(json.dumps(args) + '\\n')
version = next(arg.split('=', 1)[1] for arg in args if arg.startswith('-PminigrafVersion='))
print('MINIGRAF_RESOLVED=' + version)
print('JNA_RESOLVED=5.14.0')
print('io.github.project-minigraf:minigraf-jvm:' + version)
print('net.java.dev.jna:jna:5.14.0')
''')
        java.chmod(0o755)
        self.environment = dict(JAVA_HOME=str(java.parent.parent), WRAPPER_CALLS=str(self.log),
                                JAVA_OPTS='', GRADLE_OPTS='')

    def test_consumer_resolves_wrapper_for_both_calls_and_modes(self):
        run = subprocess.run
        for windows in [False, True]:
            for mode, version in [('local', '0.0.0-ci'), ('registry', '2.0.12'),
                                  ('registry', '3.0.0-alpha')]:
                with self.subTest(windows=windows, mode=mode, version=version):
                    self.log.unlink(missing_ok=True)
                    def spawn(args, **kwargs):
                        if args[0] == 'git':
                            return subprocess.CompletedProcess(args, 0, 'c' * 40)
                        self.assertEqual(args[0], 'bash')
                        script = args[1]
                        # Preserve a Windows Python path as $0 while Linux opens the real file.
                        argv0 = 'D:' + script.replace('/', '\\') if windows and Path(script).is_absolute() else script
                        return run(['bash', '-c', 'script=$1; shift; . "$script"',
                                    argv0, script, *args[2:]], **kwargs)
                    receipt = self.source / 'receipt.json'
                    with patch.dict(os.environ, self.environment), patch('subprocess.run', side_effect=spawn):
                        pipeline.consumer(self.source, mode, self.source / 'dist', version,
                                          'windows-x86_64' if windows else 'linux-x86_64', receipt)
                    calls = [json.loads(line) for line in self.log.read_text().splitlines()]
                    self.assertEqual([args[-1] for args in calls], ['releaseRuntimeVersions', 'test'])
                    for args in calls:
                        self.assertEqual(args[args.index('-p') + 1], 'consumer-test')
                        self.assertEqual(args[args.index('-I') + 1], str(pipeline.INIT))
                        self.assertIn('-PminigrafVersion=' + version, args)
                    self.assertEqual(json.loads(receipt.read_text())['result'], 'success')

    def test_shell_consumer_keeps_wrapper_path_valid_for_followup_test(self):
        shutil.copytree(self.repo / 'consumer-test', self.source / 'consumer-test')
        (self.source / 'm2').mkdir()
        with patch.dict(os.environ, self.environment):
            result = subprocess.run(['bash', 'consumer-test/run.sh', 'local', 'm2', '0.0.0-ci'],
                                    cwd=self.source, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([args[-1] for args in calls], ['runtimeClasspath', 'test'])


if __name__ == '__main__':
    unittest.main()
