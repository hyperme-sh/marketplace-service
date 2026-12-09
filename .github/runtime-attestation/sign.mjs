import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { basename } from 'node:path';
import { attestProvenance } from '@actions/attest';

const [manifestPath, bundlePath] = process.argv.slice(2);
if (!manifestPath || !bundlePath) {
  throw new Error('Usage: node sign.mjs MANIFEST BUNDLE');
}

const digest = createHash('sha256').update(await readFile(manifestPath)).digest('hex');
const { bundle } = await attestProvenance({
  subjects: [{ name: basename(manifestPath), digest: { sha256: digest } }],
  sigstore: 'github',
  skipWrite: true,
  token: '',
});
await writeFile(bundlePath, JSON.stringify(bundle) + '\n', { mode: 0o600, flag: 'wx' });
