"""Offline image-layer contracts; no Docker daemon or services."""
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('layers', ROOT/'scripts/assert-no-source-bundles.py')
layers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(layers)


def archive(entries):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w') as tar:
        for name, data in entries:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return output.getvalue()


def image(tmp_path, entries):
    names = [f'{i}/layer.tar' for i in range(len(entries))]
    path = tmp_path/'image.tar'
    path.write_bytes(archive([('manifest.json', json.dumps([{'Layers': names}]).encode()),
                              *[(name, archive(rows)) for name, rows in zip(names, entries)]]))
    return path


@pytest.mark.parametrize('name', ['notice-tools/prepare_notices.py', './notice-tools/supplements/LICENSE',
                                 '/notice-tools/prepare_notices.py', 'wheels/package.whl',
                                 'usr/share/doc/marketplace-service/sources/archive.tar.gz',
                                 '/usr/share/doc/marketplace-service/base-sources/source.tar'])
def test_retained_inputs_refused_even_after_whiteout(tmp_path, name):
    with pytest.raises(ValueError):
        layers.check_image(image(tmp_path, [[(name, b'input')], [('.wh.notice-tools', b''), ('.wh.wheels', b'')]]))


def test_installed_packages_and_legal_bundle_remain_allowed(tmp_path):
    assert layers.check_image(image(tmp_path, [[
        ('usr/local/lib/python3.13/site-packages/marketplace_service/app.py', b'code'),
        ('usr/share/doc/marketplace-service/LICENSE', b'license'),
        ('usr/share/doc/marketplace-service/NOTICE', b'notice'),
        ('usr/share/doc/marketplace-service/third-party/index.json', b'[]'),
        ('usr/share/doc/marketplace-service/third-party/dependency/LICENSE', b'text'),
    ]])) == 1


def test_notice_generation_is_not_in_final_stage():
    stages = (ROOT/'Dockerfile').read_text().split('FROM ')
    final = stages[-1]
    assert 'AS notices' in stages[-2]
    assert 'prepare_notices.py /third-party /notice-tools/supplements' in stages[-2]
    assert 'COPY --from=notices /third-party /usr/share/doc/marketplace-service/third-party' in final
    assert 'COPY --from=install /runtime /usr/local' in final
    assert 'COPY LICENSE NOTICE /usr/share/doc/marketplace-service/' in final
    assert 'notice-tools' not in final
    assert 'COPY wheels' not in final
