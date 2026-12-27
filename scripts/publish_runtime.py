"""Publish a main build by its Git version. No registry metadata is a release input."""
import os
import re
import subprocess
import tomllib
from pathlib import Path


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def choose_tag(version, revision, tags):
    major, minor, _ = version.split(".")
    prefix = f"v{int(major)}.{int(minor)}."
    patches = []
    for tag, commit in tags:
        if tag.startswith(prefix) and re.fullmatch(r"0|[1-9][0-9]*", tag[len(prefix):]):
            if commit == revision:
                return tag, True
            patches.append(int(tag[len(prefix):]))
    return prefix + str(max(patches, default=-1) + 1), False


def exists(ref):
    result = subprocess.run(
        ["skopeo", "inspect", "--authfile", authfile(), "--raw", "--", f"docker://{ref}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, check=False,
    )
    if result.returncode == 0:
        return True
    if re.search("manifest unknown|name unknown|manifest_unknown|name_unknown", result.stderr, re.I):
        return False
    raise RuntimeError(f"Cannot read {ref}: {result.stderr}")


def authfile():
    return str(Path(os.environ["DOCKER_CONFIG"]) / "config.json")


def image_revision(ref):
    return command("skopeo", "inspect", "--authfile", authfile(),
                   "--format", '{{ index .Labels "org.opencontainers.image.revision" }}',
                   "--", f"docker://{ref}")


def copy(source, destination):
    command("skopeo", "copy", "--authfile", authfile(), "--all", source, f"docker://{destination}")


def publish(image, repositories, version, revision, repo):
    rows = command("gh", "api", "--paginate", f"repos/{repo}/tags?per_page=100",
                   "--jq", ".[] | [.name,.commit.sha] | @tsv")
    tag, retry = choose_tag(version, revision, (row.split("\t") for row in rows.splitlines()))
    refs = [f"{name}:{tag}" for name in repositories]
    present = [exists(ref) for ref in refs]
    if not retry:
        if any(present):
            raise RuntimeError(f"{tag} already exists without a corresponding Git tag")
        command("gh", "api", "--method", "POST", f"repos/{repo}/git/refs",
                "-f", f"ref=refs/tags/{tag}", "-f", f"sha={revision}")

    source = f"docker-daemon:{image}"
    if retry and not all(present):
        # Reuse an existing copy only when its source revision is known.
        for ref, found in zip(refs, present):
            if found and image_revision(ref) == revision:
                source = f"docker://{ref}"
                break
    for ref, found in zip(refs, present):
        if not found:
            copy(source, ref)
    if command("gh", "api", f"repos/{repo}/git/ref/heads/main", "--jq", ".object.sha") == revision:
        for name in repositories:
            copy(f"docker://{name}:{tag}", f"{name}:latest")
    print(f"Published {tag} to {', '.join(repositories)}")
    return tag


if __name__ == "__main__":
    package = tomllib.loads(Path("pyproject.toml").read_text())
    server = os.environ["ACR_NAME"] + ".azurecr.io"
    repositories = ["ghcr.io/hyperme-sh/marketplace-service/runtime", f"{server}/marketplace-service"]
    publish(os.environ["LOCAL_IMAGE"], repositories, package["project"]["version"],
            os.environ["GITHUB_SHA"], os.environ["GITHUB_REPOSITORY"])
