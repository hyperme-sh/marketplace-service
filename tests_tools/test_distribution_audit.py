import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tomllib
import pytest

spec=importlib.util.spec_from_file_location('audit',Path(__file__).parents[1]/'scripts/distribution_audit.py')
audit=importlib.util.module_from_spec(spec);spec.loader.exec_module(audit)


def test_current_lock_has_exact_reviewed_git_owners():
    assert len(audit.git_inventory(Path(__file__).parents[1])) == 10


def test_accounting_depends_on_public_standalone_repository():
    root = Path(__file__).resolve().parents[1]
    dependency, = [
        row for row in audit.git_inventory(root) if row['name'] == 'controlplane-accounting'
    ]
    assert dependency['repository'] == 'hyperme-sh/controlplane-accounting'
    project = tomllib.loads((root / 'pyproject.toml').read_text())
    origin = 'https://github.com/hyperme-sh/controlplane-accounting.git'
    tag = 'v0.6.0'
    assert f'controlplane-accounting @ git+{origin}@{tag}' in project['project']['dependencies']
    lock = tomllib.loads((root / 'uv.lock').read_text())
    owner, = [row for row in lock['package'] if row['name'] == project['project']['name']]
    requirement, = [
        row for row in owner['metadata']['requires-dist'] if row['name'] == 'controlplane-accounting'
    ]
    assert requirement == {'name': 'controlplane-accounting', 'git': f'{origin}?rev={tag}'}
    assert not (root / 'packages' / 'controlplane-accounting').exists()


@pytest.mark.parametrize('path,content',[
    ('src/marketplace_service/.env','x=y'),
    ('src/marketplace_service/private-rules/policy.py','x=1'),
    ('src/marketplace_service/hosted_example.py','x=1'),
    ('src/marketplace_service/x.py','from example_provider import Charge'),
    ('src/marketplace_service/x.py','HOST="private-host.'+'ts.net"'),
])
def test_private_content_is_rejected(tmp_path,path,content):
    target=tmp_path/path;target.parent.mkdir(parents=True);target.write_text(content)
    with pytest.raises(ValueError):audit.check_tree(tmp_path,source=True)


def test_unresolved_license_is_reported_without_inventing_terms(tmp_path,monkeypatch):
    (tmp_path/'AGENTS.md').write_text('Contributor guidance')
    monkeypatch.setattr(audit,'git_inventory',lambda root:[])
    result=audit.source_audit(tmp_path)
    assert result['owner_license']=='unresolved' and result['owner_notice']=='unresolved'
    (tmp_path/'LICENSE').write_text('Apache-2.0')
    assert audit.source_audit(tmp_path)['owner_license'] == 'present'


def tar_bytes(files):
    buf=io.BytesIO()
    with tarfile.open(fileobj=buf,mode='w') as archive:
        for name,value in files.items():
            info=tarfile.TarInfo(name);info.size=len(value);archive.addfile(info,io.BytesIO(value))
    return buf.getvalue()


def test_each_layer_is_scanned_even_if_later_layer_deletes_file(tmp_path):
    archive=tmp_path/'image.tar'
    archive.write_bytes(tar_bytes({'manifest.json':json.dumps([{'Config':'config.json','Layers':['a.tar','b.tar']}]).encode(),
        'config.json':b'{"config":{"User":"65532:65532"}}',
        'a.tar':tar_bytes({'app/.env':b'test-only=value'}),
        'b.tar':tar_bytes({'app/.wh..env':b''})}))
    root=tmp_path/'layers';audit.unpack_image(archive,root)
    with pytest.raises(ValueError):audit.check_tree(root/'0'/'app')


def test_layer_traversal_is_rejected(tmp_path):
    archive=tmp_path/'image.tar'
    archive.write_bytes(tar_bytes({'manifest.json':b'[{"Config":"c","Layers":["a"]}]',
        'c':b'{"config":{"User":"65532:65532"}}','a':tar_bytes({'../outside':b'bad'})}))
    with pytest.raises(ValueError,match='Unsafe'):audit.unpack_image(archive,tmp_path/'layers')


def test_plain_dpkg_record_keeps_its_bytes_for_secret_scanning(tmp_path):
    path=tmp_path/'builtins.7.gz';path.write_bytes(b'plain alternatives metadata')
    audit.normalize_scan_names(tmp_path)
    assert (tmp_path/'builtins.7.gz.scan-text').read_bytes()==b'plain alternatives metadata'
    compressed=tmp_path/'real.gz';compressed.write_bytes(b'\x1f\x8brest')
    audit.normalize_scan_names(tmp_path)
    assert compressed.is_file()


def test_runtime_image_bytes_must_match_committed_source(tmp_path,monkeypatch):
    from types import SimpleNamespace
    source=tmp_path/'src';installed=tmp_path/'installed'
    (source/'marketplace_service').mkdir(parents=True);installed.mkdir()
    (source/'marketplace_service/app.py').write_text('x=1')
    (installed/'app.py').write_text('x=1')
    monkeypatch.setattr(audit.importlib.metadata,'distribution',lambda name:SimpleNamespace(locate_file=lambda path:installed))
    audit.verify_runtime_source(source)
    (installed/'app.py').write_text('x=2')
    with pytest.raises(ValueError,match='differs'):audit.verify_runtime_source(source)


@pytest.mark.parametrize('change', ['none', 'version', 'bytes'])
def test_notice_bundle_matches_installed_versions_and_copied_bytes(tmp_path, change):
    import hashlib
    folder=tmp_path/'third-party/example';folder.mkdir(parents=True)
    data=b'original terms';(folder/'LICENSE').write_bytes(data)
    (folder.parent/'index.json').write_text(json.dumps([{'name':'example','version':'1.0',
        'texts':{'installed/LICENSE':{'file':'LICENSE','sha256':hashlib.sha256(data).hexdigest()}}}]))
    installed=[{'name':'example','version':'2.0' if change=='version' else '1.0'}]
    if change=='bytes':(folder/'LICENSE').write_bytes(b'changed')
    if change=='none':audit.verify_notice_bundle(tmp_path,installed)
    else:
        with pytest.raises(ValueError):audit.verify_notice_bundle(tmp_path,installed)


def test_python_bom_is_parsed_before_checking_imports(tmp_path):
    module = tmp_path / 'sample.py'
    module.write_bytes(b'\xef\xbb\xbfimport os\n')
    audit.check_tree(tmp_path, source=True)
    module.write_bytes(b'\xef\xbb\xbfimport example_provider\n')
    with pytest.raises(ValueError, match='Unreviewed import'):
        audit.check_tree(tmp_path, source=True)


def test_direct_git_imports_use_project_and_owner():
    audit.check_imports(b"from controlplane_identity.security import service_tokens", "listings.py")
    with pytest.raises(ValueError, match="Unreviewed import"):
        audit.check_imports(b"import operator_ban_store", "listings.py")
