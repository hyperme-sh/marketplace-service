"""Copy only direct runtime dependencies from the verified fixture wheel set."""
from pathlib import Path
import shutil
import sys
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename


def copy(required, destination, wheels):
    names = {canonicalize_name(Requirement(line).name) for line in required.splitlines()
             if line.strip() and not line.lstrip().startswith('#')}
    for path in wheels:
        if canonicalize_name(parse_wheel_filename(path.name)[0]) in names:
            shutil.copy2(path, destination / path.name)


if __name__ == '__main__':
    copy(Path(sys.argv[1]).read_text(), Path(sys.argv[2]), [Path(p) for p in sys.argv[3:]])
