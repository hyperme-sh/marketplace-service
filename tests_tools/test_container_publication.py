"""Offline publication contracts; no registry or Docker daemon is contacted."""
import importlib.util
import os
from pathlib import Path
import subprocess
import pytest

ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('variant', ['runtime', 'core'])
@pytest.mark.parametrize('latest,revision,image_id,event,success,push',[
 ('b'*40,'a'*40,'sha256:c','push',True,False),
 ('a'*40,'a'*40,'sha256:c','push',True,True),
 ('a'*40,'b'*40,'sha256:c','push',False,False),
 ('a'*40,'a'*40,'sha256:d','push',False,False),
 ('a'*40,'a'*40,'sha256:c','pull_request',False,False),
])
def test_publish_only_current_validated_main(tmp_path,variant,latest,revision,image_id,event,success,push):
    fake='''
gh() { printf '%s\\n' "$LATEST_HEAD"; }
docker() {
 case "$1 $2" in
 'image inspect')
 if [[ "$*" == *org.opencontainers.image.revision* ]]; then printf '%s\\n' "$IMAGE_REVISION";
 else printf '%s\\n' "$IMAGE_ID"; fi ;;
 'login '*) cat >/dev/null ;;
 'push '*) printf '%s\\n' "$2" >> "$CALLS"; printf 'test: digest: %s size: 1\\n' "$PUSH_DIGEST" ;;
 'buildx imagetools') printf '%s\\n' "$PUSH_DIGEST" ;;
 *) : ;;
 esac
}
'''
    calls=tmp_path/'calls'
    env=dict(os.environ,LATEST_HEAD=latest,IMAGE_REVISION=revision,IMAGE_ID=image_id,
             GITHUB_SHA='a'*40,GITHUB_REPOSITORY='Example/Owner',QUALIFIED_REF='owner:ci-1-1',
             QUALIFIED_ID='sha256:c',DOCKER_CONFIG=str(tmp_path/'login'),GH_TOKEN='fixture',
             GITHUB_ACTOR='fixture',PUSH_DIGEST='sha256:'+'e'*64,GITHUB_OUTPUT=str(tmp_path/'output'),GITHUB_STEP_SUMMARY=str(tmp_path/'summary'),CALLS=str(calls),
             IMAGE_VARIANT=variant,GITHUB_EVENT_NAME=event,GITHUB_REF='refs/heads/main')
    result=subprocess.run(['bash','-c',fake+(ROOT/'scripts/publish-test-container.sh').read_text()],env=env,capture_output=True,text=True)
    assert (result.returncode==0)==success,result.stderr
    assert calls.exists()==push
    if push:assert calls.read_text().strip()==f'ghcr.io/example/owner/{variant}:test'


def test_no_artifact_publication_and_no_pr_registry_credentials():
    workflows=ROOT/'.github/workflows'
    for path in workflows.glob('*.yml'):
        source=path.read_text()
        assert 'upload-artifact' not in source
        assert 'download-artifact' not in source
        assert 'actions/release-channel' not in source
    prep=(workflows/'preparation.yml').read_text()
    assert 'packages: write' not in prep
    assert 'docker push' not in prep
    assert '--network none' in prep
    main=(workflows/'package.yml').read_text()
    assert 'branches: [main]' in main
    assert 'cancel-in-progress: false' in main
    assert 'packages: write' in main
    assert 'publish-test-container.sh' in main


def test_fixture_selection_excludes_dev_only_packages(tmp_path):
    spec=importlib.util.spec_from_file_location('runtime_copy',ROOT/'scripts/copy-runtime-fixtures.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    wheels=[]
    for name in ['runtime_dep','dev_dep']:
        path=tmp_path/f'{name}-1.0-py3-none-any.whl';path.write_bytes(name.encode());wheels.append(path)
    dest=tmp_path/'out';dest.mkdir()
    module.copy('runtime-dep @ git+https://example.invalid/repo@abc\n# comment\n',dest,wheels)
    assert [p.name for p in dest.iterdir()]==['runtime_dep-1.0-py3-none-any.whl']


def test_neutral_publication_is_trusted_main_only():
    source=(ROOT/'.github/workflows/core.yml').read_text()
    assert 'branches: [main]' in source
    assert 'pull_request:' not in source
    assert 'workflow_dispatch:' not in source
    assert "github.event_name == 'push' && github.ref == 'refs/heads/main'" in source
    assert 'IMAGE_VARIANT: core' in source
    assert 'cancel-in-progress: false' in source
    assert 'bash scripts/check-package.sh --fixtures' in source


def test_runtime_test_publishes_the_audited_neutral_image():
    workflow = (ROOT / '.github/workflows/package.yml').read_text()
    assert 'create-github-app-token' not in workflow
    assert 'build-hosted-adapter' not in workflow
    assert 'hosted-notice' not in workflow
    assert workflow.count('docker build ') == 1
    build = workflow.index('docker build --network none')
    audit = workflow.index('bash scripts/check-distribution.sh --image')
    qualified = workflow.index('QUALIFIED_REF=')
    publish = workflow.index('bash scripts/publish-test-container.sh')
    assert build < audit < qualified < publish
