# Exercise registry version creation without any registry or Azure access.

from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / '.github/workflows/publish-azure-runtime.yml').read_text()
PUBLISH = (ROOT / '.github/workflows/publish-azure-runtime-image.yml').read_text()


class AzureRuntimeContract(unittest.TestCase):
    def test_publication_and_signature_have_separate_permissions(self):
        trigger, jobs = WORKFLOW.split('\njobs:\n')
        admission, publish = jobs.split('\n  publish:\n')
        sign, verify = admission.split('\n  verify:\n')
        self.assertIn('  workflow_dispatch:', trigger)
        self.assertNotIn('pull_request', trigger)
        self.assertIn("github.ref_type == 'branch' && (github.ref == 'refs/heads/main' || inputs.verify_only)", sign)
        self.assertIn("github.ref == 'refs/heads/main' && !inputs.verify_only", publish)
        self.assertNotIn('azure/login', sign)
        self.assertNotIn('packages: write', sign)
        self.assertIn('id-token: write', sign)
        self.assertNotIn('attestations:', sign)
        self.assertIn('verify_only:', trigger)
        signer = (ROOT / '.github/runtime-attestation/sign.mjs').read_text()
        self.assertIn("sigstore: 'github'", signer)
        self.assertIn('skipWrite: true', signer)
        self.assertIn('uses: ./.github/workflows/publish-azure-runtime-image.yml', publish)
        self.assertIn('workflow_call:', PUBLISH)
        self.assertIn("github.event_name == 'workflow_dispatch'", PUBLISH)
        self.assertIn("github.ref == 'refs/heads/main'", PUBLISH)
        self.assertIn('github.workflow_ref == format(', PUBLISH)
        self.assertIn('environment: acr-runtime-release', PUBLISH)
        self.assertIn('gh attestation verify', verify)
        self.assertIn('--bundle "$work/bundle.json"', verify)
        self.assertIn('sourceRepositoryIdentifier', verify)
        self.assertIn('--source-ref "$GITHUB_REF"', verify)
        self.assertIn('--source-digest "$GITHUB_SHA"', verify)
        self.assertIn('--signer-digest "$GITHUB_SHA"', verify)
        self.assertNotIn('id-token: write', verify)
        self.assertNotIn('attestations:', verify)
        self.assertNotIn('packages: write', verify)
        self.assertNotIn('GH_TOKEN:', PUBLISH.split('    steps:', 1)[0])
        self.assertIn('needs: [sign, verify]', publish)
        self.assertIn('needs.sign.outputs.manifest', publish)

    def test_verification_and_publication_share_owner_source_version_check(self):
        binder = WORKFLOW.split('          if [[ "$VERIFY_ONLY" != true ]]; then\n', 1)[1]
        tag_check, shared_checks = binder.split('\n          fi\n', 1)
        self.assertIn('git/ref/tags/$VERSION_TAG', tag_check)
        self.assertIn('version-policy.yml/runs', tag_check)
        self.assertIn('-f event=push -f branch="$VERSION_TAG" -f head_sha="$revision"', tag_check)
        self.assertIn('contents/pyproject.toml?ref=$revision', shared_checks)
        self.assertIn('"${VERSION_TAG#v}"', shared_checks)

    def test_publication_resolves_historical_and_current_moving_tags(self):
        block = PUBLISH.split('          revision=$(printf', 1)[1]
        block = block.split('          snapshot="$DOCKER_CONFIG/verified"', 1)[0]
        self.assertIn('$repository:sha-$revision', block)
        self.assertIn('$repository:latest', block)
        self.assertIn('$repository:test', block)
        self.assertIn('No registry tag matches the signed digest', block)

    def test_version_copy_distinguishes_missing_drift_and_provider_failure(self):
        body = PUBLISH.split('          manifest_digest() {\n', 1)[1].split('          revision=$(printf', 1)[0]
        script = 'manifest_digest() {\n' + '\n'.join(
            line[10:] if line.startswith('          ') else line for line in body.splitlines()
        )
        mock = r'''
docker() {
  case "$1 $2 $3" in
    'buildx imagetools inspect')
      [[ "$6" == '{{printf "%s" .Manifest.Digest}}' ]] || return 8
      case "$STATUS" in
        exact) printf '%s\n' "$DIGEST";;
        drift) printf 'sha256:%064d\n' 2;;
        missing) printf 'ERROR: %s: not found\n' "$4" >&2; return 1;;
        unauthorized) printf 'ERROR: authentication required\n' >&2; return 1;;
      esac ;;
    *) return 9;;
  esac
}

skopeo() {
  printf '%s\n' "$*" > "$CALLS"
}
'''
        with tempfile.TemporaryDirectory() as temp:
            for status, success, copy in (
                    ('exact', True, False), ('drift', False, False),
                    ('missing', True, True), ('unauthorized', False, False)):
                with self.subTest(status=status):
                    calls = Path(temp) / status
                    result = subprocess.run(
                        ['bash', '-euo', 'pipefail', '-c',
                         mock + script + '\nensure_version "fixture.azurecr.io/test:v1.2.3"'],
                        env={'STATUS': status, 'DIGEST': 'sha256:' + 'a' * 64,
                             'DOCKER_CONFIG': temp, 'CALLS': str(calls), 'snapshot': temp},
                        capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(result.returncode == 0, success, result.stderr)
                    self.assertEqual(calls.exists(), copy)


if __name__ == '__main__':
    unittest.main()
