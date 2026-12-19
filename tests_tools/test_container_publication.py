"""Offline publication contracts; no registry or Docker daemon is contacted."""
import importlib.util
import os
from pathlib import Path
import subprocess
import pytest

ROOT=Path(__file__).resolve().parents[1]

def _publish_fake(extra=''):
    return '''
gh() { printf '%s\\n' "$LATEST_HEAD"; }
docker() {
 case "$1 $2" in
 'image inspect')
 if [[ "$*" == *org.opencontainers.image.revision* ]]; then printf '%s\\n' "$IMAGE_REVISION";
 else printf '%s\\n' "$IMAGE_ID"; fi ;;
 'login'*) cat >/dev/null ;;
 'push'*) printf '%s\\n' "$2" >> "$CALLS"; printf 'latest: digest: %s size: 1\\n' "$PUSH_DIGEST" ;;
 'pull'*)
 if [[ "$2" == *:sha-* ]]; then
   case "$SHA_PULL" in
     ok) printf '%s\\n' "$2" >> "$PULLS"; return 0 ;;
     fail) return 1 ;;
     *) return 1 ;;
   esac
 fi
 printf '%s\\n' "$2" >> "$PULLS"; return 0 ;;
 'buildx imagetools')
 if [[ "$*" == *create* ]]; then printf '%s\\n' create >> "$IMAGETOOLS"; fi
 if [[ "$3" == inspect ]]; then
   if [[ "$4" == *:sha-* ]]; then
    if [[ "$SHA_LOOKUP" == missing && -f "$IMAGETOOLS" ]]; then
     printf '%s\\n' "$PUSH_DIGEST"
    else
     case "$SHA_LOOKUP" in
      missing) printf 'ERROR: %s: not found\\n' "$4" >&2; return 1 ;;
      transient) printf 'ERROR: authentication required\\n' >&2; return 1 ;;
      present) printf '%s\\n' "$PUSH_DIGEST" ;;
     esac
    fi
   else
    printf '%s\\n' "$PUSH_DIGEST"
   fi
 fi
 return 0 ;;
 'tag'*) return 0 ;;
 'logout'*) return 0 ;;
 *) return 1 ;;
 esac
}
''' + extra

@pytest.mark.parametrize('variant', ['runtime', 'core'])
@pytest.mark.parametrize('latest,revision,image_id,event,success,push',[
 ('b'*40,'a'*40,'sha256:c','push',True,False),
 ('a'*40,'a'*40,'sha256:c','push',True,True),
 ('a'*40,'b'*40,'sha256:c','push',False,False),
 ('a'*40,'a'*40,'sha256:d','push',False,False),
 ('a'*40,'a'*40,'sha256:c','pull_request',False,False),
])
def test_publish_only_current_validated_main(tmp_path,variant,latest,revision,image_id,event,success,push):
    calls=tmp_path/'calls'
    env=dict(os.environ,LATEST_HEAD=latest,IMAGE_REVISION=revision,IMAGE_ID=image_id,
             GITHUB_SHA='a'*40,GITHUB_REPOSITORY='Example/Owner',QUALIFIED_REF='owner:ci-1-1',
             QUALIFIED_ID='sha256:c',DOCKER_CONFIG=str(tmp_path/'login'),GH_TOKEN='fixture',
             GITHUB_ACTOR='fixture',PUSH_DIGEST='sha256:'+'e'*64,GITHUB_OUTPUT=str(tmp_path/'output'),GITHUB_STEP_SUMMARY=str(tmp_path/'summary'),CALLS=str(calls),
             PULLS=str(tmp_path/'pulls'),IMAGETOOLS=str(tmp_path/'imagetools'),SHA_LOOKUP='missing',SHA_PULL='',
             IMAGE_VARIANT=variant,GITHUB_EVENT_NAME=event,GITHUB_REF='refs/heads/main')
    (tmp_path/'login').mkdir()
    result=subprocess.run(['bash','-c',_publish_fake()+(ROOT/'scripts/publish-test-container.sh').read_text()],env=env,capture_output=True,text=True)
    assert (result.returncode==0)==success,result.stderr
    assert calls.exists()==push
    if push:
        assert calls.read_text().strip()==f'ghcr.io/example/owner/{variant}:latest'
        assert tmp_path.joinpath('imagetools').exists()
        assert 'create' in tmp_path.joinpath('imagetools').read_text()


def test_publish_reuses_matching_immutable_sha_tag(tmp_path):
    calls=tmp_path/'calls'
    env=dict(os.environ,LATEST_HEAD='a'*40,IMAGE_REVISION='a'*40,IMAGE_ID='sha256:c',
             GITHUB_SHA='a'*40,GITHUB_REPOSITORY='Example/Owner',QUALIFIED_REF='owner:ci-1-1',
             QUALIFIED_ID='sha256:c',DOCKER_CONFIG=str(tmp_path/'login'),GH_TOKEN='fixture',
             GITHUB_ACTOR='fixture',PUSH_DIGEST='sha256:'+'e'*64,GITHUB_OUTPUT=str(tmp_path/'output'),
             GITHUB_STEP_SUMMARY=str(tmp_path/'summary'),CALLS=str(calls),
             PULLS=str(tmp_path/'pulls'),IMAGETOOLS=str(tmp_path/'imagetools'),SHA_LOOKUP='present',SHA_PULL='ok',
             IMAGE_VARIANT='runtime',GITHUB_EVENT_NAME='push',GITHUB_REF='refs/heads/main')
    (tmp_path/'login').mkdir()
    result=subprocess.run(['bash','-c',_publish_fake()+(ROOT/'scripts/publish-test-container.sh').read_text()],env=env,capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert not tmp_path.joinpath('imagetools').exists()


def test_publish_refuses_immutable_conflict_before_latest_push(tmp_path):
    calls=tmp_path/'calls'
    env=dict(os.environ,LATEST_HEAD='a'*40,IMAGE_REVISION='a'*40,IMAGE_ID='sha256:other',
             GITHUB_SHA='a'*40,GITHUB_REPOSITORY='Example/Owner',QUALIFIED_REF='owner:ci-1-1',
             QUALIFIED_ID='sha256:c',DOCKER_CONFIG=str(tmp_path/'login'),GH_TOKEN='fixture',
             GITHUB_ACTOR='fixture',PUSH_DIGEST='sha256:'+'e'*64,GITHUB_OUTPUT=str(tmp_path/'output'),
             GITHUB_STEP_SUMMARY=str(tmp_path/'summary'),CALLS=str(calls),
             PULLS=str(tmp_path/'pulls'),IMAGETOOLS=str(tmp_path/'imagetools'),SHA_LOOKUP='present',SHA_PULL='ok',
             IMAGE_VARIANT='runtime',GITHUB_EVENT_NAME='push',GITHUB_REF='refs/heads/main')
    (tmp_path/'login').mkdir()
    result=subprocess.run(['bash','-c',_publish_fake()+(ROOT/'scripts/publish-test-container.sh').read_text()],env=env,capture_output=True,text=True)
    assert result.returncode != 0
    assert not calls.exists()


def test_publish_fails_closed_on_transient_immutable_lookup(tmp_path):
    calls=tmp_path/'calls'
    env=dict(os.environ,LATEST_HEAD='a'*40,IMAGE_REVISION='a'*40,IMAGE_ID='sha256:c',
             GITHUB_SHA='a'*40,GITHUB_REPOSITORY='Example/Owner',QUALIFIED_REF='owner:ci-1-1',
             QUALIFIED_ID='sha256:c',DOCKER_CONFIG=str(tmp_path/'login'),GH_TOKEN='fixture',
             GITHUB_ACTOR='fixture',PUSH_DIGEST='sha256:'+'e'*64,GITHUB_OUTPUT=str(tmp_path/'output'),
             GITHUB_STEP_SUMMARY=str(tmp_path/'summary'),CALLS=str(calls),
             PULLS=str(tmp_path/'pulls'),IMAGETOOLS=str(tmp_path/'imagetools'),SHA_LOOKUP='transient',SHA_PULL='',
             IMAGE_VARIANT='runtime',GITHUB_EVENT_NAME='push',GITHUB_REF='refs/heads/main')
    (tmp_path/'login').mkdir()
    result=subprocess.run(['bash','-c',_publish_fake()+(ROOT/'scripts/publish-test-container.sh').read_text()],env=env,capture_output=True,text=True)
    assert result.returncode != 0
    assert not calls.exists()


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


def test_workflows_do_not_publish_environment_channel_tags():
    banned=(':test',':prod',':staging',':dev')
    promotion=(ROOT/'.github/workflows/publish-azure-runtime-image.yml').read_text()
    assert ':test' in promotion
    assert 'docker push' not in promotion
    assert 'imagetools create' not in promotion
    for path in (ROOT/'.github/workflows').glob('*.yml'):
        if path.name == 'publish-azure-runtime-image.yml':
            continue
        text=path.read_text()
        for marker in banned:
            assert marker not in text, f'{path.name} still references {marker}'
    script=(ROOT/'scripts/publish-test-container.sh').read_text()
    for marker in banned:
        assert marker not in script