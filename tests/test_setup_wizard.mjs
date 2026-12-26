import assert from 'node:assert/strict';
import test from 'node:test';
import { addFile, generateFiles, importManifest } from '../site/setup.mjs';

const input = {
  repository: 'actions/checkout',
  tag: 'v7.0.1',
  source: 'LICENSE',
  target: 'vendor/checkout-LICENSE',
  branch: 'main',
  mode: 'manual',
};
const templates = {
  manifestSchema: 'https://example.com/vendored.schema.json',
  cliTag: 'v1.0.0',
  drift: 'branches: [main]\n',
  hosted: '{"extends":["github>forbish/contractor"]}\n',
  selfHosted: { packageRules: [{ postUpgradeTasks: { fileFilters: ['.github/contractor.json5', 'vendor/**'] } }] },
  runner: '{}\n',
  renovateWorkflow: 'name: Renovate\n',
};

test('generates a manifest and drift workflow for the selected default branch', () => {
  const files = generateFiles({ ...input, branch: 'release/stable' }, templates);
  assert.deepEqual(Object.keys(files), ['.github/contractor.json5', '.github/workflows/vendored-sync.yml']);
  assert.deepEqual(JSON.parse(files['.github/contractor.json5']).vendors[0], {
    id: 'actions/checkout',
    datasource: 'github-tags',
    depName: 'actions/checkout',
    versioning: 'semver',
    currentValue: 'v7.0.1',
    fetch: { type: 'github-tagged-files', repo: 'actions/checkout' },
    files: [{ source: 'LICENSE', target: 'vendor/checkout-LICENSE' }],
  });
  assert.equal(files['.github/workflows/vendored-sync.yml'], 'branches: ["release/stable"]\n');
});

test('treats the plus in a branch name as literal in the Actions filter', () => {
  const files = generateFiles({ ...input, branch: 'release/stable+test' }, templates);
  const pattern = JSON.parse(files['.github/workflows/vendored-sync.yml'].slice('branches: '.length));
  assert.deepEqual(pattern, ['release/stable\\+test']);
});

test('opts in to a separate hosted writer only on compatible releases and paths', () => {
  const options = { ...input, mode: 'hosted', completePr: true };
  const available = { ...templates, hostedWorkflow: 'name: Complete PR' };
  const path = '.github/workflows/contractor-complete.yml';
  assert.throws(() => generateFiles(options, templates), { field: 'mode' });
  assert.equal(generateFiles(options, available)[path], available.hostedWorkflow);
  assert.equal(generateFiles({ ...options, completePr: false }, available)[path], undefined);
  assert.equal(generateFiles({ ...options, mode: 'self-hosted' }, available)[path], undefined);
  assert.throws(() => generateFiles({ ...options, target: '.github/workflows/test.yml' }, available),
    { field: 'target' });
});

test('selects hosted or self-hosted files and tracks the exact target', () => {
  const hosted = generateFiles({ ...input, mode: 'hosted' }, templates);
  assert.equal(hosted['.github/renovate.json5'], templates.hosted);
  assert.equal(Object.keys(hosted).length, 3);
  const selfHosted = generateFiles({ ...input, target: 'schemas/checkout-LICENSE', mode: 'self-hosted' }, templates);
  const config = JSON.parse(selfHosted['.github/renovate.json5']);
  assert.deepEqual(config.packageRules[0].postUpgradeTasks.fileFilters, ['.github/contractor.json5', 'schemas/checkout-LICENSE']);
  assert.equal(selfHosted['.github/renovate-runner.json'], templates.runner);
  assert.equal(selfHosted['.github/workflows/renovate.yml'], templates.renovateWorkflow);
  assert.equal(templates.selfHosted.packageRules[0].postUpgradeTasks.fileFilters[1], 'vendor/**');
  assert.equal(JSON.parse(selfHosted['.github/contractor.json5']).vendors.length, 1);
});

test('opts into tracking a CLI copy alongside a direct URL in self-hosted mode', () => {
  const settings = {
    ...input, sourceType: 'url-files', mode: 'self-hosted', commitCli: 'on',
    url: 'https://example.com/config.json', digest: 'b'.repeat(64),
  };
  const target = 'vendor/vendored/sync-vendored.py';
  const files = generateFiles(settings, templates);
  const manifest = JSON.parse(files['.github/contractor.json5']);
  assert.equal(manifest.vendors.length, 2);
  assert.deepEqual(manifest.vendors[1], {
    id: 'forbish/contractor',
    depName: 'forbish/contractor',
    fetch: { type: 'github-tagged-files', repo: 'forbish/contractor' },
    datasource: 'github-releases',
    versioning: 'semver',
    currentValue: templates.cliTag,
    files: [{ source: 'tools/sync-vendored.py', target, executable: true }],
  });
  assert.deepEqual(JSON.parse(files['.github/renovate.json5']).packageRules[0].postUpgradeTasks.fileFilters,
    ['.github/contractor.json5', target]);
  manifest.vendors[1].currentValue = 'v1.1.0';
  assert.deepEqual(JSON.parse(generateFiles(settings, templates, manifest)['.github/contractor.json5']), manifest);
  assert.equal(JSON.parse(generateFiles({ ...settings, mode: 'manual' }, templates)['.github/contractor.json5']).vendors.length, 1);
  const conflicting = addFile({ vendors: [] }, { ...input, target });
  assert.throws(() => generateFiles(settings, templates, conflicting), { field: 'target' });
});

test('exports an unambiguous selector for a tracked entry sharing an upstream name', () => {
  const tracked = addFile({ vendors: [] }, input);
  const manifest = addFile(tracked, { ...input, tag: 'v6.0.0', target: 'vendor/manual-LICENSE' });
  manifest.vendors[1].trackUpdates = false;
  const files = generateFiles({ ...input, mode: 'self-hosted' }, templates, manifest);
  const [generated, manual] = JSON.parse(files['.github/contractor.json5']).vendors;
  assert.equal(generated.id, 'vendored-actions/checkout');
  assert.equal(generated.depName, input.repository);
  assert.deepEqual(manual, manifest.vendors[1]);
  assert.equal(manifest.vendors[0].id, input.repository);
  assert.deepEqual(JSON.parse(files['.github/renovate.json5']).packageRules[0].postUpgradeTasks.fileFilters,
    ['.github/contractor.json5', input.target]);
});

test('changes an imported main-branch CLI copy to releases without moving other files', () => {
  const settings = { ...input, mode: 'self-hosted', commitCli: 'on' };
  const cli = { source: 'tools/sync-vendored.py', target: 'vendor/vendored/sync-vendored.py', executable: true };
  const other = { source: 'README.md', target: 'vendor/vendored/README.md' };
  const previous = {
    id: 'vendored-cli', depName: 'forbish/contractor',
    datasource: 'git-refs', versioning: 'git',
    fetch: { type: 'github-ref-files', repo: 'forbish/contractor' },
    currentValue: 'main', currentDigest: 'a'.repeat(40),
    files: [cli, other],
  };
  const files = generateFiles(settings, templates, { vendors: [previous] });
  const [original, tracked] = JSON.parse(files['.github/contractor.json5']).vendors;
  assert.deepEqual(original, { ...previous, files: [other] });
  assert.equal(tracked.currentValue, 'v1.0.0');
  assert.equal(tracked.currentDigest, undefined);
  assert.equal(tracked.datasource, 'github-releases');
  assert.deepEqual(tracked.files, [cli]);
  assert.deepEqual(previous.files, [cli, other]);
});

test('rejects invalid input before exposing files', () => {
  for (const change of [
    { repository: 'https://github.com/actions/checkout' },
    { tag: 'invalid tag' },
    { source: '../LICENSE' },
    { target: '/LICENSE' },
    { target: 'nested/.GIT/config' },
    { target: 'tools/sync-vendored.py' },
    { target: 'vendor/*/LICENSE' },
    { branch: 'main\n malicious: true' },
  ]) assert.throws(() => generateFiles({ ...input, ...change }, templates));
});

test('exports a versionless direct URL with a checksum and no Renovate config', () => {
  const digest = 'a'.repeat(64);
  const files = generateFiles({
    ...input, sourceType: 'url-files', mode: 'self-hosted', url: 'https://example.com/project/config.json', digest,
  }, templates);
  assert.deepEqual(Object.keys(files), ['.github/contractor.json5', '.github/workflows/vendored-sync.yml']);
  assert.deepEqual(JSON.parse(files['.github/contractor.json5']).vendors[0], {
    id: input.target,
    fetch: { type: 'url-files' },
    files: [{ target: input.target, url: 'https://example.com/project/config.json', digest: 'sha256:' + digest }],
  });
  assert.throws(() => generateFiles({ ...input, sourceType: 'url-files', url: 'https://example.com/file', digest: 'wrong' }, templates), { field: 'digest' });
});

test('groups selected release members and keeps URL archive hashes distinct', () => {
  const available = { ...templates, archiveSupport: true };
  const opts = { ...input, sourceType: 'github-release-asset', asset: 'tools.zip', archiveMember: 'dist/tool' };
  assert.throws(() => generateFiles(opts, templates), { field: 'archiveMember' });
  const first = addFile({ vendors: [] }, opts);
  const both = addFile(first, { ...opts, target: 'config', archiveMember: 'etc/config' });
  assert.equal(both.vendors.length, 1);
  assert.deepEqual(both.vendors[0].files.map(f => f.archiveMember), ['dist/tool', 'etc/config']);
  for (const archiveMember of ['../tool', '/tool', 'a//b', 'tool/*', 'C:/tool']) {
    assert.throws(() => generateFiles({ ...opts, archiveMember }, available), { field: 'archiveMember' });
  }
  const fixed = generateFiles({ ...opts, sourceType: 'url-files', url: 'https://example.org/file.tgz',
    digest: 'b'.repeat(64) }, available);
  const manifest = importManifest({ vendors: [] }, fixed['.github/contractor.json5']);
  const file = manifest.vendors[0].files[0];
  assert.equal(file.archiveDigest, 'sha256:' + 'b'.repeat(64));
  assert.equal(file.digest, undefined);
  delete file.archiveDigest;
  assert.throws(() => importManifest({ vendors: [] }, JSON.stringify(manifest)));
});

test('exports a GitHub commit pin for a reference without a release version', () => {
  const commit = 'a'.repeat(40);
  const files = generateFiles({
    ...input, sourceType: 'github-ref-files', ref: 'main', commit, mode: 'hosted', source: 'docs/User Guide.md',
  }, templates);
  assert.deepEqual(JSON.parse(files['.github/contractor.json5']).vendors[0], {
    id: input.repository,
    datasource: 'git-refs',
    depName: input.repository,
    packageName: 'https://github.com/actions/checkout',
    versioning: 'git',
    currentValue: 'main',
    currentDigest: commit,
    fetch: { type: 'github-ref-files', repo: input.repository },
    files: [{ target: input.target, source: 'docs/User Guide.md' }],
  });
  assert.ok(files['.github/renovate.json5']);
  assert.throws(() => generateFiles({ ...input, sourceType: 'github-ref-files', ref: 'main', commit: 'main' }, templates), { field: 'commit' });
});

test('exports a release asset with its filename and executable mode', () => {
  const files = generateFiles({
    ...input, sourceType: 'github-release-asset', asset: 'tool-linux-amd64', executable: 'on',
  }, templates);
  const [vendor] = JSON.parse(files['.github/contractor.json5']).vendors;
  assert.deepEqual(vendor.fetch, { type: 'github-release-asset', repo: input.repository, asset: 'tool-linux-amd64' });
  assert.deepEqual(vendor.files, [{ target: input.target, executable: true }]);
});

test('syncs unsupported tag names without asking Renovate to track them', () => {
  const files = generateFiles({ ...input, tag: 'snapshot-2026-12-09' }, templates);
  const [vendor] = JSON.parse(files['.github/contractor.json5']).vendors;
  assert.equal(vendor.currentValue, 'snapshot-2026-12-09');
  assert.equal(vendor.trackUpdates, false);
  assert.equal(generateFiles({ ...input, mode: 'hosted', tag: 'snapshot-2026-12-09' }, templates)['.github/renovate.json5'], undefined);
});

test('validates imported entries and sends literal targets to Renovate', () => {
  const manifest = addFile({ vendors: [] }, input);
  const [entry] = manifest.vendors;
  const target = './vendor/[draft].json';
  entry.files[0].target = target;
  const imported = importManifest({ vendors: [] }, JSON.stringify(manifest));
  assert.equal(imported.vendors[0].files[0].target, target);
  const files = generateFiles({ ...input, mode: 'self-hosted' }, templates, imported);
  assert.deepEqual(JSON.parse(files['.github/renovate.json5']).packageRules[0].postUpgradeTasks.fileFilters,
    ['.github/contractor.json5', 'vendor/\\[draft\\].json']);
  delete entry.fetch.repo;
  assert.throws(() => importManifest({ vendors: [] }, JSON.stringify(manifest)), /actions\/checkout.*repository/);
});

test('imports an existing manifest and adds files across repositories and pins', () => {
  const original = {
    $schema: './schemas/custom.json',
    vendors: [{
      id: 'existing',
      depName: input.repository,
      datasource: 'github-tags',
      versioning: 'semver',
      currentValue: input.tag,
      fetch: { type: 'github-tagged-files', repo: input.repository },
      files: [{ source: 'LICENSE', target: 'vendor/existing', digest: 'sha256:' + 'a'.repeat(64) }],
    }],
  };
  let manifest = importManifest({ vendors: [] }, JSON.stringify(original));
  manifest = addFile(manifest, { ...input, target: 'docs/README', source: 'README.md' });
  manifest = addFile(manifest, { ...input, repository: 'owner/other', target: 'config/settings.json' });
  manifest = addFile(manifest, { ...input, tag: 'v7.0.2', target: 'vendor/old-pin' });
  assert.equal(manifest.$schema, original.$schema);
  assert.equal(manifest.vendors[0].id, 'existing');
  assert.deepEqual(manifest.vendors[0].files[0], original.vendors[0].files[0]);
  assert.equal(manifest.vendors[0].files.length, 2);
  assert.equal(manifest.vendors.length, 3);
  assert.equal(new Set(manifest.vendors.map(vendor => vendor.id)).size, 3);
  assert.throws(() => addFile(manifest, { ...input, target: 'vendor/existing' }), { field: 'target' });
  const files = generateFiles({ ...input, mode: 'self-hosted' }, templates, manifest);
  assert.deepEqual(JSON.parse(files['.github/contractor.json5']), {
    ...manifest,
    vendors: [...manifest.vendors.slice(0, 2), { ...manifest.vendors[2], id: 'vendored-actions/checkout' }],
  });
  assert.deepEqual(JSON.parse(files['.github/renovate.json5']).packageRules[0].postUpgradeTasks.fileFilters,
    ['.github/contractor.json5', 'vendor/existing', 'docs/README', 'config/settings.json', 'vendor/old-pin']);
});

test('merges a pasted manifest into the list without dropping pending files', () => {
  const queued = addFile({ vendors: [] }, input);
  const existing = addFile({ vendors: [] }, { ...input, repository: 'owner/another', target: 'vendor/another' });
  const merged = importManifest(queued, JSON.stringify(existing));
  assert.deepEqual(merged.vendors.map(vendor => vendor.id), ['owner/another', input.repository]);
  assert.throws(() => importManifest(queued, '{"vendors":[null]}'));
  assert.throws(() => importManifest(queued, JSON.stringify({ vendors: [
    ...existing.vendors, { ...existing.vendors[0], id: 'duplicate-target' },
  ] })), { field: 'target' });
  assert.deepEqual(queued.vendors[0].files, [{ source: input.source, target: input.target }]);
});

test('imports JSON5 comments and trailing commas and exports strict JSON', () => {
  const imported = importManifest({ vendors: [] }, "{ // tracked files\n vendors: [], }");
  const files = generateFiles(input, templates, addFile(imported, input));
  assert.equal(JSON.parse(files['.github/contractor.json5']).vendors.length, 1);
});

test('keeps the wizard, self-hosted filters and pinned legacy CLI in sync', () => {
  const files = generateFiles({ ...input, mode: 'self-hosted' }, { ...templates, manifestPath: 'contractor.yml' });
  assert.ok(JSON.parse(files['contractor.yml']).vendors.length);
  const rule = JSON.parse(files['.github/renovate.json5']).packageRules[0];
  assert.deepEqual(rule.matchFileNames, ['contractor.yml']);
  assert.equal(rule.postUpgradeTasks.fileFilters[0], 'contractor.yml');
});

test('preserves fixed URL polling limits and rejects invalid overrides', () => {
  const file = { target: 'vendor/data', url: 'https://example.org/data', digest: 'sha256:' + 'a'.repeat(64), maxCheckBytes: 42 };
  const load = () => importManifest({ vendors: [] }, JSON.stringify({
    vendors: [{ id: 'data', fetch: { type: 'url-files' }, files: [file] }],
  }));
  assert.equal(load().vendors[0].files[0].maxCheckBytes, 42);
  file.maxCheckBytes = 0;
  assert.throws(load, /maxCheckBytes/);
});
