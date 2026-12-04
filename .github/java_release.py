"""Java binding workflow adapter."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).parent / 'release'))
import release
from release import ReleaseError
import storage

SETTINGS = json.loads((Path(__file__).parent / 'release/config.json').read_text())
GROUP = 'io.github.project-minigraf'
GROUP_PATH = 'io/github/project-minigraf/minigraf-jvm'
INIT = Path(__file__).with_name('java-release.init.gradle').resolve()
NATIVES = {
    'x86_64-unknown-linux-gnu': 'linux/x86_64/libminigraf_ffi.so',
    'aarch64-unknown-linux-gnu': 'linux/aarch64/libminigraf_ffi.so',
    'x86_64-unknown-linux-musl': 'linux-musl/x86_64/libminigraf_ffi.so',
    'aarch64-unknown-linux-musl': 'linux-musl/aarch64/libminigraf_ffi.so',
    'universal2': 'macos/universal/libminigraf_ffi.dylib',
    'x86_64-pc-windows-msvc': 'windows/x86_64/minigraf_ffi.dll',
    'aarch64-pc-windows-msvc': 'windows/aarch64/minigraf_ffi.dll',
}


def command(args, cwd=None, capture=False):
    result = storage.run(args, cwd=cwd, text=True, check=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else None


def plan_release(event, env):
    manual = env['GITHUB_EVENT_NAME'] == 'workflow_dispatch'
    inputs = event.get('inputs', {}) if manual else event.get('client_payload', {})
    tag = inputs.get('version', '')
    release.version(tag)
    repository = env['GITHUB_REPOSITORY']
    default = storage.api(f'repos/{repository}')['default_branch']
    plan = release.route(tag, env['GITHUB_EVENT_NAME'], env['GITHUB_WORKFLOW_REF'], default, repository,
                         rehearsal=manual and inputs.get('rehearsal') in (True, 'true'),
                         alias=inputs.get('source_alias', '') if manual else '',
                         candidate=inputs.get('candidate', '') if manual else '')
    if plan['major'] == 2 and plan['source_branch'] != 'v2.x':
        raise ReleaseError('Java 2.x must use its real v2.x branch, never stale main')
    plan.update(repository=repository, default_branch=default, workflow_sha=env['GITHUB_WORKFLOW_SHA'],
                origin={'run_id': int(env['GITHUB_RUN_ID']), 'attempt': int(env['GITHUB_RUN_ATTEMPT'])})
    tag_ref = storage.api(f'repos/{repository}/git/ref/tags/{tag}', absent_ok=True)
    plan['production_decision'] = 'resume' if tag_ref else 'prepare'
    plan['resume'] = bool(tag_ref) and not plan['rehearsal']
    if env.get('GITHUB_OUTPUT'):
        outputs({key: plan[key] for key in ['tag', 'semver', 'rehearsal', 'resume']})
    plan['source_sha'] = storage.branch_sha(repository, plan['source_branch'])
    if plan['resume']:
        if tag_ref['object']['type'] != 'tag':
            raise ReleaseError(f'recovery-conflict: {tag} has no original evidence pointer')
        obj = storage.api(f"repos/{repository}/git/tags/{tag_ref['object']['sha']}")
        try:
            pointer = json.loads(obj['message'])
            if obj['object']['type'] != 'commit' or pointer['prepared_sha'] != obj['object']['sha']:
                raise ValueError('tag commit does not match evidence pointer')
        except (ValueError, KeyError) as error:
            raise ReleaseError(f'recovery-conflict: invalid evidence pointer in {tag}: {error}') from error
        plan['pointer'] = pointer
        plan['prepared_sha'] = obj['object']['sha']
    elif not plan['rehearsal'] and maven_files(plan['semver'], publication_names(plan['semver'])):
        raise ReleaseError(f'recovery-conflict: Maven {tag} exists without original tagged evidence')
    return plan


def restore(pointer, repository, default_branch, target):
    try:
        identity = pointer['identity']
        origin = identity['origin']
        workflow = storage.api(f'repos/{repository}/actions/workflows/release.yml')
        run = storage.api(f"repos/{repository}/actions/runs/{origin['run_id']}")
        artifact = storage.api(f"repos/{repository}/actions/artifacts/{pointer['artifact_id']}")
        jobs = storage.pages(f"repos/{repository}/actions/runs/{origin['run_id']}/attempts/{origin['attempt']}/jobs", 'jobs')
        release.authenticate_origin(identity, run, artifact, jobs, repository, default_branch, workflow['id'])
        if artifact['digest'] != 'sha256:' + pointer['artifact_digest']:
            raise ReleaseError('artifact archive digest differs from tag pointer')
        data = storage.read_bytes(f"https://api.github.com/repos/{repository}/actions/artifacts/{pointer['artifact_id']}/zip")
        target.mkdir(parents=True, exist_ok=True)
        archive = target / 'original.zip'
        archive.write_bytes(data)
        if storage.sha256(archive) != pointer['artifact_digest']:
            raise ReleaseError('original artifact archive digest mismatch')
        storage.extract(archive, target)
        recovered = json.loads((target / 'release.json').read_text())
        if recovered != identity:
            raise ReleaseError('original identity differs from tag pointer')
        release.reconcile(identity['artifacts'], artifact_digests(target / 'dist'), {})
        archive.unlink()
        return identity
    except (ReleaseError, KeyError, ValueError, OSError, zipfile.BadZipFile) as error:
        raise ReleaseError(f'recovery-conflict: original evidence unavailable or invalid: {error}') from error


def wait_registry(semver, attempts=20):
    reason = 'missing or yanked'
    for attempt in range(attempts):
        try:
            body = storage.read_bytes('https://index.crates.io/mi/ni/minigraf').decode()
            entries = [json.loads(line) for line in body.splitlines()]
            matches = [entry for entry in entries if entry['vers'] == semver]
            if len(matches) == 1 and matches[0]['yanked'] is False:
                return
        except (ReleaseError, ValueError, KeyError) as error:
            reason = str(error)
        if attempt + 1 < attempts:
            time.sleep(15)
    raise ReleaseError(f'minigraf {semver}: registry index not ready after {attempts} attempts ({reason})')


def host_target():
    output = command(['rustc', '-vV'], capture=True)
    return next(line.removeprefix('host: ') for line in output.splitlines() if line.startswith('host: '))


def check_source(source, target, plan=None):
    manifest = (source / 'Cargo.toml').read_text()
    declaration = release.dependency(manifest)
    if plan:
        semver, candidate = plan['semver'], plan['candidate']
    else:
        candidate = declaration.get('rev', '')
        semver = None
        if 'git' in declaration and not re.fullmatch('[0-9a-f]{40}', candidate):
            raise ReleaseError(f'minigraf: CI requires an exact Git revision, got {candidate!r}')
    metadata = json.loads(command(['cargo', 'metadata', '--locked', '--format-version', '1',
                                   '--filter-platform', target], cwd=source, capture=True))
    return release.provenance(manifest, (source / 'Cargo.lock').read_text(), metadata, semver, candidate)


def is_ancestor(source, ancestor, descendant):
    result = storage.run(['git', 'merge-base', '--is-ancestor', ancestor, descendant], cwd=source)
    if result.returncode not in (0, 1):
        raise ReleaseError(f'git ancestry check failed for {ancestor} in {descendant}')
    return result.returncode == 0


def prepare(plan, source, transport):
    transport.mkdir(parents=True, exist_ok=True)
    if plan['resume']:
        command(['git', 'fetch', 'origin', f"refs/heads/{plan['source_branch']}"], cwd=source)
        release.resume_decision(plan['prepared_sha'],
                                is_ancestor(source, plan['prepared_sha'], 'FETCH_HEAD'), True)
        command(['git', 'checkout', '--detach', plan['prepared_sha']], cwd=source)
        dependency = check_source(source, host_target(), plan)
        original = restore(plan['pointer'], plan['repository'], plan['default_branch'], transport / 'original')
        if (original['tag'] != plan['tag'] or original['prepared_sha'] != plan['prepared_sha']
                or original['dependency'] != dependency or original['source_branch'] != plan['source_branch']
                or original['write_target'] != plan['write_target']):
            raise ReleaseError(f"recovery-conflict: {plan['tag']} does not match original tested source")
        plan['dependency'] = dependency
    else:
        manifest = source / 'Cargo.toml'
        manifest.write_text(release.convert_manifest(manifest.read_text(), plan['semver'],
                            plan['candidate'], SETTINGS['core_url']))
        stamp_java(source, plan)
        if not plan['candidate']:
            wait_registry(plan['semver'])
        command(['cargo', 'update', '-p', 'minigraf'], cwd=source)
        plan['dependency'] = check_source(source, host_target(), plan)
        command(['git', 'config', 'user.name', 'github-actions[bot]'], cwd=source)
        command(['git', 'config', 'user.email', 'github-actions[bot]@users.noreply.github.com'], cwd=source)
        command(['git', 'add', 'Cargo.toml', 'Cargo.lock', 'README.md', 'java/README.md'], cwd=source)
        diff = storage.run(['git', 'diff', '--cached', '--quiet'], cwd=source)
        if diff.returncode == 1:
            command(['git', 'commit', '-m', f"chore: release {plan['tag']}"], cwd=source)
        elif diff.returncode != 0:
            raise ReleaseError('git diff failed before release preparation')
        plan['prepared_sha'] = command(['git', 'rev-parse', 'HEAD'], cwd=source, capture=True)
        command(['git', 'bundle', 'create', str((transport / 'source.bundle').resolve()), 'HEAD'], cwd=source)
    plan['lock_digest'] = storage.text_sha256(source / 'Cargo.lock')
    storage.write_json(transport / 'plan.json', plan)
    return plan


def require_production(plan):
    if plan['rehearsal']:
        raise ReleaseError('rehearsal cannot enter a production write stage')


def tag_release(plan, source):
    require_production(plan)
    existing = storage.api(f"repos/{plan['repository']}/git/ref/tags/{plan['tag']}", absent_ok=True)
    if existing:
        pointer = tag_pointer(plan)
        if pointer != plan['pointer']:
            raise ReleaseError(f"recovery-conflict: {plan['tag']} has different tested evidence")
        return
    if plan['resume']:
        raise ReleaseError(f"recovery-conflict: original tag {plan['tag']} disappeared")
    branch = plan['write_target']
    remote = command(['git', 'ls-remote', '--exit-code', 'origin', f'refs/heads/{branch}'],
                     cwd=source, capture=True)
    if remote.split()[0] != plan['source_sha']:
        raise ReleaseError(f'branch {branch} advanced before tagging; prepare and test again')
    command(['git', 'config', 'user.name', 'github-actions[bot]'], cwd=source)
    command(['git', 'config', 'user.email', 'github-actions[bot]@users.noreply.github.com'], cwd=source)
    pointer_file = source.parent / 'tag-evidence.json'
    storage.write_json(pointer_file, plan['pointer'])
    command(['git', 'tag', '-a', plan['tag'], plan['prepared_sha'], '-F', str(pointer_file.resolve())], cwd=source)
    command(['git', 'push', '--atomic', 'origin', f"{plan['prepared_sha']}:refs/heads/{branch}",
             f"refs/tags/{plan['tag']}:refs/tags/{plan['tag']}"], cwd=source)


def tag_pointer(plan):
    ref = storage.api(f"repos/{plan['repository']}/git/ref/tags/{plan['tag']}")
    if ref['object']['type'] != 'tag':
        raise ReleaseError(f"recovery-conflict: {plan['tag']} lacks tested identity")
    tag = storage.api(f"repos/{plan['repository']}/git/tags/{ref['object']['sha']}")
    pointer = json.loads(tag['message'])
    if (tag['object']['type'] != 'commit' or tag['object']['sha'] != plan['prepared_sha']
            or pointer['prepared_sha'] != plan['prepared_sha']):
        raise ReleaseError(f"recovery-conflict: {plan['tag']} commit differs")
    return pointer


def materialize(source, prepared):
    plan = json.loads((prepared / 'plan.json').read_text())
    command(['git', 'fetch', str((prepared / 'source.bundle').resolve()), 'HEAD'], cwd=source)
    command(['git', 'checkout', '--detach', plan['prepared_sha']], cwd=source)
    if (command(['git', 'rev-parse', 'HEAD'], cwd=source, capture=True) != plan['prepared_sha']
            or storage.text_sha256(source / 'Cargo.lock') != plan['lock_digest']):
        raise ReleaseError('prepared commit or Cargo.lock does not match release plan')


def outputs(values):
    with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
        for key, value in values.items():
            if isinstance(value, (str, int, bool)):
                text = str(value).lower() if isinstance(value, bool) else str(value)
                if '\n' in text or '\r' in text:
                    raise ReleaseError(f'invalid output {key}')
                stream.write(f'{key}={text}\n')


def load_plan(path):
    return json.loads(path.read_text()) if path.is_file() else None


def guard_build(args, plan):
    targets = os.environ.get('RUST_TARGETS', '').split() or [host_target()]
    dependency = None
    for target in targets:
        current = check_source(args.source, target, plan)
        if dependency is not None and current != dependency:
            raise ReleaseError(f'minigraf: differing provenance for {target}')
        dependency = current
    if plan and (dependency != plan['dependency'] or storage.text_sha256(args.source / 'Cargo.lock') != plan['lock_digest']):
        raise ReleaseError('minigraf: build graph or Cargo.lock differs from prepared evidence')
    if os.environ.get('PROVENANCE_FILE'):
        storage.write_json(os.environ['PROVENANCE_FILE'], dict(dependency=dependency,
                           prepared_sha=command(['git', 'rev-parse', 'HEAD'], cwd=args.source, capture=True)))


def summarize(args, plan):
    plan['artifacts'] = artifact_digests(args.dist)
    consumers = {leg: 'not completed' for leg in SETTINGS['platforms']}
    for path in args.receipts.glob('consumer-*.json'):
        receipt = json.loads(path.read_text())
        consumers[receipt['leg']] = receipt['result']
    summary = release.rehearsal_summary(plan, consumers, [], [])
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as stream:
        stream.write(summary)
    storage.write_json(args.evidence / 'rehearsal.json', dict(plan, consumers=consumers, pushed_refs=[], deleted_refs=[]))


def stamp_java(source, plan):
    coordinate = (r'(io\.github\.project-minigraf:minigraf-jvm:)'
                  r'[0-9]+\.[0-9]+\.[0-9]+'
                  r'(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?'
                  r'(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?')
    installation = re.compile(
        r'^[ \t]*implementation(?:[ \t]*(?P<call>\()[ \t]*|[ \t]+)'
        r'(?P<quote>["\'])' + coordinate +
        r'(?P=quote)(?(call)[ \t]*\))[ \t]*;?[ \t]*(?://[^\r\n]*)?$', re.MULTILINE)
    for name in ['README.md', 'java/README.md']:
        path = source / name
        original = path.read_text()
        if not installation.search(original):
            raise ReleaseError(f'{path}: missing minigraf-jvm installation coordinate')
        text = re.sub(coordinate, lambda m: m[1] + plan['semver'], original)
        text, xml_count = re.subn(r'(<artifactId>minigraf-jvm</artifactId>\s*<version>)[^<]+',
                                  lambda m: m[1] + plan['semver'], text)
        if not xml_count:
            raise ReleaseError(f'{path}: missing minigraf-jvm installation coordinate')
        path.write_text(text)


def namespace(source):
    contract = (source / 'consumer-test/src/test/kotlin/QuickstartTest.kt').read_text()
    if 'import io.github.project_minigraf.minigraf.MiniGrafDb' in contract:
        config = source / 'uniffi.toml'
        if not config.is_file() or tomllib.loads(config.read_text()).get('bindings', {}).get('kotlin', {}).get('package_name') != 'io.github.project_minigraf.minigraf':
            raise ReleaseError(f'{config}: new namespace contract requires package_name')
        return 'io/github/project_minigraf/minigraf'
    if 'import uniffi.minigraf_ffi.MiniGrafDb' in contract:
        return 'uniffi/minigraf_ffi'
    raise ReleaseError('consumer-test: unrecognized MiniGrafDb namespace')


def check_resolution(output, version):
    selected = re.findall(r'^MINIGRAF_RESOLVED=(.*)$', output, re.MULTILINE)
    if selected != [version]:
        raise ReleaseError(f'minigraf-jvm: requested {version}, resolved {selected}')
    if not re.findall(r'^JNA_RESOLVED=\S+$', output, re.MULTILINE):
        raise ReleaseError('minigraf-jvm does not resolve JNA')


def publication_names(version):
    return [f'minigraf-jvm-{version}' + suffix for suffix in ['.jar', '-sources.jar', '-javadoc.jar', '.pom', '.module']]


def artifact_digests(root):
    return {p.name: storage.sha256(p) for p in sorted(root.glob('*'))
            if p.is_file() and p.suffix in {'.jar', '.pom', '.module'}}


def compare_rebuild(original, rebuilt):
    actual = artifact_digests(rebuilt)
    if actual != original:
        changed = sorted(k for k in original.keys() | actual.keys() if original.get(k) != actual.get(k))
        raise ReleaseError(f'recovery-conflict: rebuilt files differ: {changed}')


def maven_files(version, names):
    result = {}
    for name in names:
        url = f'https://repo.maven.apache.org/maven2/{GROUP_PATH}/{version}/{name}'
        data = storage.read_bytes(url, absent_ok=True)
        if data is None:
            continue
        digest = hashlib.sha256(data).hexdigest()
        checksum = storage.read_bytes(url + '.sha256', absent_ok=True)
        if checksum is not None and checksum.decode().strip().lower() != digest:
            raise ReleaseError(f'recovery-conflict: Maven checksum differs for {name}')
        result[name] = digest
    return result


def central_get(path):
    token = base64.b64encode((os.environ['CENTRAL_TOKEN_USERNAME'] + ':' + os.environ['CENTRAL_TOKEN_PASSWORD']).encode()).decode()
    request = urllib.request.Request('https://central.sonatype.com/api/v1/publisher/' + path)
    request.add_unredirected_header('Authorization', 'Bearer ' + token)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except (urllib.error.URLError, OSError) as error:
        raise ReleaseError(f'recovery-conflict: Central {path}: {error}') from error


def central_inventory():
    for page in range(1000):
        data = json.loads(central_get(f'deployments?namespace={GROUP}&page={page}&size=100'))
        if data['page'] != page:
            raise ReleaseError('recovery-conflict: Central pagination mismatch')
        yield from data['deployments']
        if page + 1 >= data['pageCount']:
            return
    raise ReleaseError('recovery-conflict: Central pagination bound exceeded')


def central_deployments(version, names):
    deployments = {}
    for attempt in range(20):
        for deployment in central_inventory():
            deployments[deployment['deploymentId']] = deployment
        unresolved = sorted(identifier for identifier, deployment in deployments.items()
                            if not deployment['deploymentComponents'])
        if not unresolved:
            break
        if attempt == 19:
            raise ReleaseError(f'recovery-conflict: Central deployments {unresolved} not indexed after 20 attempts')
        time.sleep(15)
    result = []
    purl = f'pkg:maven/{GROUP}/minigraf-jvm@{version}'
    for deployment in deployments.values():
        if not any(c['purl'] == purl for c in deployment['deploymentComponents']):
            continue
        if deployment['deploymentState'] == 'FAILED':
            raise ReleaseError(f'recovery-conflict: Central deployment {deployment["deploymentId"]}: FAILED; inspect validation errors in Central Portal before retrying')
        identifier = urllib.parse.quote(deployment['deploymentId'], safe='')
        files = {name: hashlib.sha256(central_get(f'deployment/{identifier}/download/{GROUP_PATH}/{version}/{name}')).hexdigest()
                 for name in names}
        result.append(dict(deploymentId=deployment['deploymentId'], deploymentState=deployment['deploymentState'], files=files))
    return result


def central_decision(original, published, deployments):
    release.reconcile(original, original, published)
    for deployment in deployments:
        if deployment['deploymentState'] not in {'PENDING', 'VALIDATING', 'VALIDATED', 'PUBLISHING', 'PUBLISHED'}:
            raise ReleaseError(f'recovery-conflict: Central deployment {deployment["deploymentId"]}: {deployment["deploymentState"]}')
        if deployment['files'] != original:
            raise ReleaseError(f'recovery-conflict: Central deployment {deployment["deploymentId"]} differs from tested files')
    if published == original:
        return 'published'
    if deployments:
        return 'existing'
    if published:
        raise ReleaseError('recovery-conflict: partial Maven publication without a recoverable Central deployment')
    return 'upload'


def locked_command(source, args, capture=False):
    lock = storage.text_sha256(source / 'Cargo.lock')
    result = command(args, cwd=source, capture=capture)
    if storage.text_sha256(source / 'Cargo.lock') != lock:
        raise ReleaseError('Cargo.lock changed during build')
    return result


def gradle(source, project, tasks, capture=False):
    return locked_command(source, ['bash', 'java/gradlew',
                          '--no-daemon', '-I', str(INIT), '-p', project, *tasks], capture)


def check_jar(dist, version, ns):
    base = f'minigraf-jvm-{version}'
    expected = set(publication_names(version))
    if set(artifact_digests(dist)) != expected:
        raise ReleaseError(f'{dist}: expected Maven artifacts {sorted(expected)}')
    with zipfile.ZipFile(dist / (base + '.jar')) as jar:
        names = jar.namelist()
        classes = [name for name in names if name.endswith('/MiniGrafDb.class')]
        if classes != [ns + '/MiniGrafDb.class']:
            raise ReleaseError(f'{base}: incorrect namespace {classes}, expected {ns}')
        natives = {name for name in names if name.startswith('natives/') and not name.endswith('/')}
        if natives != {'natives/' + name for name in NATIVES.values()}:
            raise ReleaseError(f'{base}: incorrect natives {sorted(natives)}')
        versions = [line for line in jar.read('META-INF/MANIFEST.MF').decode().splitlines()
                    if line.startswith('Implementation-Version:')]
        expected_versions = [f'Implementation-Version: {version}'] if ns == 'io/github/project_minigraf/minigraf' else []
        if versions != expected_versions:
            raise ReleaseError(f'{base}: incorrect Implementation-Version')
    pom = ET.fromstring((dist / (base + '.pom')).read_text())
    for element in pom.iter():
        element.tag = element.tag.split('}')[-1]
    if [pom.findtext(key) for key in ['groupId', 'artifactId', 'version']] != [GROUP, 'minigraf-jvm', version]:
        raise ReleaseError(f'{base}: Maven coordinates differ')
    jna = [d for d in pom.findall('./dependencies/dependency') if d.findtext('artifactId') == 'jna']
    if len(jna) != 1 or [jna[0].findtext(key) for key in ['groupId', 'version', 'scope']] != ['net.java.dev.jna', '5.14.0', 'runtime']:
        raise ReleaseError(f'{base}: JNA runtime metadata differs')


def ci_native_identity(source, provenance, version, prefix):
    # Ordinary CI may reuse natives built with different floating toolchain
    # versions. This identity verifies source/dependency consistency, not a
    # compiler-version lock; see ci-artifacts.md for the policy and limits.
    sha = command(['git', 'rev-parse', 'HEAD'], cwd=source, capture=True)
    receipt = json.loads(provenance.read_text())
    if (not isinstance(receipt, dict) or set(receipt) != {'dependency', 'prepared_sha'}
            or receipt['prepared_sha'] != sha):
        raise ReleaseError(f'{provenance}: source differs from guarded commit {sha}')
    return dict(schema=1, source_sha=sha, dependency=receipt['dependency'],
                lock_sha256=storage.text_sha256(source / 'Cargo.lock'),
                workflow_sha=os.environ['GITHUB_WORKFLOW_SHA'],
                repository=os.environ['GITHUB_REPOSITORY'], run_id=os.environ['GITHUB_RUN_ID'],
                artifact_prefix=prefix, version=version)


def native_rust_targets(target):
    return (['aarch64-apple-darwin', 'x86_64-apple-darwin']
            if target == 'universal2' else [target])


def record_ci_native(source, receipts, target, version, prefix):
    if target not in NATIVES:
        raise ReleaseError(f'unknown native target {target}')
    filename = Path(NATIVES[target]).name
    identity = ci_native_identity(source, receipts / f'provenance-{target}.json', version, prefix)
    storage.write_json(source / 'out/ci-native.json', dict(
        identity, target=target, rust_targets=native_rust_targets(target), filename=filename,
        sha256=storage.sha256(source / 'out' / filename),
        run_attempt=int(os.environ['GITHUB_RUN_ATTEMPT'])))


def verify_ci_natives(source, staging, receipts, version, prefix):
    """Accept earlier attempts only inside this run's exact guarded source/target set."""
    identity = ci_native_identity(source, receipts / 'provenance-jar.json', version, prefix)
    current_attempt = int(os.environ['GITHUB_RUN_ATTEMPT'])
    expected = {prefix + 'native-' + target for target in NATIVES}
    actual = {path.name for path in staging.iterdir()} if staging.is_dir() else set()
    errors = []
    if expected != actual:
        errors.append(f'missing targets: {sorted(expected - actual)}; unexpected entries: {sorted(actual - expected)}')
    for target, resource in NATIVES.items():
        directory = staging / (prefix + 'native-' + target)
        filename = Path(resource).name
        try:
            if directory.is_symlink() or not directory.is_dir():
                raise ReleaseError('missing native directory')
            files = list(directory.iterdir())
            if ({path.name for path in files} != {filename, 'ci-native.json'}
                    or any(path.is_symlink() or not path.is_file() for path in files)):
                raise ReleaseError('expected exactly the native binary and ci-native.json')
            manifest = json.loads((directory / 'ci-native.json').read_text())
            if not isinstance(manifest, dict):
                raise ReleaseError('native manifest is not an object')
            attempt = manifest.get('run_attempt')
            if type(attempt) is not int or not 1 <= attempt <= current_attempt:
                raise ReleaseError('invalid or future producer attempt')
            wanted = dict(identity, target=target, rust_targets=native_rust_targets(target),
                          filename=filename, sha256=storage.sha256(directory / filename),
                          run_attempt=attempt)
            different = sorted(key for key in wanted.keys() | manifest.keys()
                               if key not in wanted or key not in manifest
                               or wanted[key] != manifest[key])
            if different:
                raise ReleaseError(f'manifest mismatch: {different}')
        except (ReleaseError, OSError, ValueError) as error:
            errors.append(f'{target}: {error}')
    if errors:
        raise ReleaseError('CI native artifact verification failed before assembly: '
                           + '; '.join(errors)
                           + '. Retry the affected native jobs for the pinned source; '
                           'if the retained artifacts expired, rebuild the native set.')


def assemble(source, staging, dist, version, prefix='', ci_receipts=None):
    if ci_receipts is not None:
        verify_ci_natives(source, staging, ci_receipts, version, prefix)
    ns = namespace(source)
    resources = source / 'java/src/main/resources/natives'
    if resources.exists():
        shutil.rmtree(resources)
    for target, name in NATIVES.items():
        dest = resources / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(staging / (prefix + 'native-' + target) / Path(name).name, dest)
    locked_command(source, ['cargo', 'build', '--locked', '--release'])
    os.environ['RELEASE_VERSION'] = version
    tasks = ['clean', 'generateKotlinBindings', 'publishReleasePublicationToDistRepository']
    gradle(source, 'java', tasks)
    built = source / 'java/build/m2' / GROUP_PATH / version
    check_jar(built, version, ns)
    dist.mkdir(parents=True, exist_ok=True)
    for name in artifact_digests(built):
        shutil.copy2(built / name, dist / name)
    original = artifact_digests(dist)
    gradle(source, 'java', tasks)
    compare_rebuild(original, built)


def consumer(source, mode, dist, version, leg, receipt):
    sha = command(['git', 'rev-parse', 'HEAD'], cwd=source, capture=True)
    args = [f'-PminigrafVersion={version}']
    artifacts = artifact_digests(dist) if mode == 'local' else {}
    if mode == 'local':
        repo = source / 'consumer-m2'
        dest = repo / GROUP_PATH / version
        dest.mkdir(parents=True, exist_ok=True)
        for name in artifacts:
            shutil.copy2(dist / name, dest / name)
        args.append('-PminigrafRepo=' + str(repo.resolve()))
    elif mode != 'registry':
        raise ReleaseError(f'unknown consumer mode {mode}')
    result = 'failure'
    try:
        selected = gradle(source, 'consumer-test', [*args, '-q', 'releaseRuntimeVersions'], capture=True)
        check_resolution(selected, version)
        gradle(source, 'consumer-test', [*args, 'test'])
        result = 'success'
    finally:
        storage.write_json(receipt, dict(leg=leg, result=result, prepared_sha=sha,
                           version=version, mode=mode, artifacts=artifacts))


def seal(plan, dist, receipts):
    artifacts = artifact_digests(dist)
    expected = set(publication_names(plan['semver']))
    if set(artifacts) != expected:
        raise ReleaseError(f'incomplete Maven artifacts: {sorted(artifacts)}')
    consumers = {}
    for leg in SETTINGS['platforms']:
        path = receipts / f'consumer-{leg}.json'
        expected = dict(leg=leg, result='success', mode='local', version=plan['semver'],
                        prepared_sha=plan['prepared_sha'], artifacts=artifacts)
        if not path.is_file() or json.loads(path.read_text()) != expected:
            raise ReleaseError(f'missing or conflicting consumer evidence for {leg}')
        consumers[leg] = 'success'
    for leg in [*NATIVES, 'jar']:
        path = receipts / f'provenance-{leg}.json'
        if not path.is_file() or json.loads(path.read_text()) != dict(dependency=plan['dependency'], prepared_sha=plan['prepared_sha']):
            raise ReleaseError(f'missing or conflicting provenance for {leg}')
    return release.identity_record(plan, artifacts, consumers)


def publication_files(plan, target):
    require_production(plan)
    pointer = tag_pointer(plan)
    original = restore(pointer, plan['repository'], plan['default_branch'], target / 'original')
    for key in ['tag', 'prepared_sha', 'source_branch', 'write_target', 'semver']:
        if original[key] != plan[key]:
            raise ReleaseError(f'recovery-conflict: original {key} differs for {plan["tag"]}')
    expected = original['artifacts']
    published = maven_files(plan['semver'], expected)
    missing = release.reconcile(expected, expected, published)
    deployments = central_deployments(plan['semver'], expected) if missing else []
    decision = central_decision(expected, published, deployments)
    storage.write_json(target / 'publication.json', dict(decision=decision, deployments=deployments))
    return decision


def rebuild_publication(source, evidence, version):
    original = json.loads((evidence / 'original/release.json').read_text())
    dist = evidence / 'original/dist'
    resources = source / 'java/src/main/resources/natives'
    if resources.exists():
        shutil.rmtree(resources)
    with zipfile.ZipFile(dist / f'minigraf-jvm-{version}.jar') as jar:
        for name in NATIVES.values():
            target = resources / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(jar.read('natives/' + name))
    locked_command(source, ['cargo', 'build', '--locked', '--release'])
    os.environ['RELEASE_VERSION'] = version
    gradle(source, 'java', ['clean', 'generateKotlinBindings', 'publishReleasePublicationToDistRepository'])
    compare_rebuild(original['artifacts'], source / 'java/build/m2' / GROUP_PATH / version)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=['plan', 'prepare', 'materialize', 'guard', 'run', 'java-test', 'ci-native', 'assemble',
                                         'consumer', 'seal', 'tag', 'publish-plan', 'rebuild', 'publish', 'summary'])
    parser.add_argument('--source', type=Path, default=Path('source'))
    parser.add_argument('--prepared', type=Path, default=Path('prepared'))
    parser.add_argument('--dist', type=Path, default=Path('dist'))
    parser.add_argument('--receipts', type=Path, default=Path('receipts'))
    parser.add_argument('--evidence', type=Path, default=Path('evidence'))
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    plan = load_plan(args.prepared / 'plan.json')
    stage = args.stage
    if stage == 'plan':
        plan = plan_release(json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()), os.environ)
        storage.write_json(args.prepared / 'plan.json', plan)
        outputs(dict(plan, checkout_sha=plan.get('prepared_sha', plan['source_sha']), attempt=plan['origin']['attempt']))
    elif stage == 'prepare':
        outputs(prepare(plan, args.source, args.prepared))
    elif stage == 'materialize':
        materialize(args.source, args.prepared)
    elif stage == 'guard':
        guard_build(args, plan)
    elif stage == 'run':
        locked_command(args.source, args.command)
    elif stage == 'java-test':
        namespace(args.source)
        locked_command(args.source, ['cargo', 'build', '--release', '--locked'])
        gradle(args.source, 'java', ['generateKotlinBindings', 'copyLocalNative'])
        gradle(args.source, 'java', ['test'])
        target = host_target()
        if 'musl' in target and not (args.source / 'java/src/main/resources/natives/linux-musl/x86_64/libminigraf_ffi.so').is_file():
            raise ReleaseError('missing Alpine local native')
        if ((args.source / 'bench/nightly.sh').is_file() and platform.system() == 'Linux'
                and platform.machine() == 'x86_64' and not list(Path('/lib').glob('ld-musl-*'))):
            gradle(args.source, 'java', ['jar'])
            gradle(args.source, 'bench/manual', ['test'])
            command([sys.executable, '-I', '-m', 'unittest', 'discover', '-s', 'bench/tests', '-v'], cwd=args.source)
    elif stage == 'ci-native':
        if plan is not None:
            raise ReleaseError('prepared releases require an explicit artifact suffix')
        record_ci_native(args.source, args.receipts, os.environ['NATIVE_TARGET'],
                         os.environ['VERSION'], os.environ['ARTIFACT_PREFIX'])
    elif stage == 'assemble':
        ci_receipts = args.receipts if os.environ.get('REUSE_CI_NATIVES') == 'true' else None
        if ci_receipts is not None and plan is not None:
            raise ReleaseError('prepared releases require an explicit artifact suffix')
        assemble(args.source, Path('natives-staging'), args.dist, os.environ['VERSION'],
                 os.environ.get('ARTIFACT_PREFIX', ''), ci_receipts=ci_receipts)
    elif stage == 'consumer':
        consumer(args.source, os.environ.get('CONSUMER_MODE', 'local'), args.dist, os.environ['VERSION'],
                 os.environ['LEG'], args.receipts / f'consumer-{os.environ["LEG"]}.json')
    elif stage == 'seal':
        plan['origin'] = dict(run_id=int(os.environ['GITHUB_RUN_ID']), attempt=int(os.environ['GITHUB_RUN_ATTEMPT']))
        identity = seal(plan, args.dist, args.receipts)
        args.evidence.mkdir(parents=True, exist_ok=True)
        for source, name in [(args.prepared, 'prepared'), (args.dist, 'dist'), (args.receipts, 'receipts')]:
            shutil.copytree(source, args.evidence / name)
        storage.write_json(args.evidence / 'release.json', identity)
    elif stage == 'tag':
        if not plan['resume']:
            identity = json.loads((args.evidence / 'release.json').read_text())
            plan['pointer'] = dict(identity=identity, prepared_sha=plan['prepared_sha'],
                                   artifact_id=int(os.environ['ARTIFACT_ID']), artifact_digest=os.environ['ARTIFACT_DIGEST'])
            restore(plan['pointer'], plan['repository'], plan['default_branch'], args.evidence / 'authenticated')
        tag_release(plan, args.source)
    elif stage == 'publish-plan':
        decision = publication_files(plan, args.evidence)
        outputs({'upload': decision == 'upload'})
        print(f'{plan["tag"]}: Central decision {decision}')
    elif stage == 'rebuild':
        require_production(plan)
        rebuild_publication(args.source, args.evidence, plan['semver'])
    elif stage == 'publish':
        require_production(plan)
        original = json.loads((args.evidence / 'original/release.json').read_text())
        decision = central_decision(original['artifacts'], maven_files(plan['semver'], original['artifacts']),
                                    central_deployments(plan['semver'], original['artifacts']))
        if decision == 'upload':
            os.environ['RELEASE_VERSION'] = plan['semver']
            os.environ['TESTED_RELEASE_IDENTITY'] = str((args.evidence / 'original/release.json').resolve())
            gradle(args.source, 'java', ['publishAllPublicationsToCentralPortal'])
        print(f'{plan["tag"]}: {decision}; exact-version registry verification follows')
    elif stage == 'summary':
        summarize(args, plan)


if __name__ == '__main__':
    try:
        main()
    except (ReleaseError, subprocess.CalledProcessError, KeyError, ValueError, OSError) as error:
        sys.exit(f'::error::{error}')
