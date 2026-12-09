"""Reject retained source bundles and build inputs in every final image layer."""
import json
from pathlib import PurePosixPath
import sys
import tarfile


def check_image(path):
    # Read all layers, including entries hidden by later whiteouts. Never extract.
    with tarfile.open(path) as image:
        manifests = json.load(image.extractfile('manifest.json'))
        if len(manifests) != 1:
            raise ValueError('Expected one qualified image')
        layers = manifests[0]['Layers']
        if not isinstance(layers, list) or not layers:
            raise ValueError('Expected runtime image layers')
        for name in layers:
            with tarfile.open(fileobj=image.extractfile(name)) as layer:
                for member in layer:
                    parts = PurePosixPath(member.name.lstrip('/')).parts
                    if '..' in parts:
                        raise ValueError('Invalid image layer path')
                    if parts and parts[0] in ('notice-tools', 'wheels'):
                        raise ValueError('Build input remains in image layer')
                    if parts[:3] == ('usr', 'share', 'doc') and len(parts) >= 5:
                        if parts[4] in ('sources', 'debian-sources', 'base-sources'):
                            raise ValueError('Source bundle remains in image layer')
    return len(layers)


if __name__ == '__main__':
    count = check_image(sys.argv[1])
    print('No source bundles or build inputs in any of the %d image layers' % count)
