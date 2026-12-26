import JSON5 from 'json5';
import { load, JSON_SCHEMA } from 'js-yaml';

const hostedPath = '.github/workflows/contractor-complete.yml';
const driftPath = '.github/workflows/vendored-sync.yml';
const renovatePath = '.github/renovate.json5';
const runnerPath = '.github/renovate-runner.json';
const renovateWorkflowPath = '.github/workflows/renovate.yml';
const cliTarget = 'vendor/vendored/sync-vendored.py';
const reservedTargets = [
  'contractor.yml', 'vendored.json', '.contractorrc',
  ...['json', 'jsonc', 'json5'].flatMap(ext =>
    ['contractor', '.github/contractor', '.gitlab/contractor', '.contractorrc'].map(base => base + '.' + ext)),
  'tools/sync-vendored.py', driftPath, hostedPath, renovatePath, runnerPath, renovateWorkflowPath,
];

function relativePath(path) {
  return path.split('/').every(part =>
    /^[a-z\d._-]+$/i.test(part) && !['.', '..', '.git'].includes(part.toLowerCase()) &&
    !part.endsWith('.'));
}

function reject(field, message) {
  throw Object.assign(new Error(message), { field });
}

function json(value) {
  return JSON.stringify(value, null, 2) + '\n';
}

function gitRef(value) {
  return typeof value === 'string' && /^[a-z\d._+/-]+$/i.test(value) &&
    !value.startsWith('-') && !value.includes('..') &&
    value.split('/').every(part => part && !part.startsWith('.') && !part.endsWith('.') && !part.endsWith('.lock'));
}

function tagVersioning(tag) {
  const semver = tag.match(/^v?(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-([a-zA-Z\d-]+(?:\.[a-zA-Z\d-]+)*))?(?:\+[a-zA-Z\d-]+(?:\.[a-zA-Z\d-]+)*)?$/);
  if (semver && !semver[1]?.split('.').some(part => /^0\d+$/.test(part))) return 'semver';
  const prefix = tag.match(/^v?(\d+(?:\.\d+)*)/i)?.[1];
  return prefix && prefix.split('.').length <= 6 &&
    (!/^[a-f\d]{7,40}$/.test(tag) || /^\d+$/.test(tag)) ? 'loose' : null;
}

function validMember(path) {
  return typeof path === 'string' && !/[\\:*?\[\]\u0000-\u001f]/.test(path) &&
    path.split('/').every(part => part && part !== '.' && part !== '..');
}

function vendorEntry({ sourceType, repository, tag, source, target, asset, url, digest, ref, commit, executable, archiveMember }) {
  const file = { target };
  if (archiveMember) {
    if (!validMember(archiveMember)) reject('archiveMember', 'Enter one exact relative path inside the archive.');
    file.archiveMember = archiveMember;
  }
  if (executable) file.executable = true;
  if (sourceType === 'url-files') {
    let parsed;
    try {
      parsed = new URL(url);
    } catch {
      reject('url', 'Enter the full HTTP or HTTPS download URL.');
    }
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password) {
      reject('url', 'Enter an HTTP or HTTPS download URL without credentials.');
    }
    if (!/^(?:sha256:)?[a-f\d]{64}$/i.test(digest)) {
      reject('digest', 'Enter the 64-character SHA-256 checksum.');
    }
    file.url = parsed.href;
    file[archiveMember ? 'archiveDigest' : 'digest'] = 'sha256:' + digest.toLowerCase().replace(/^sha256:/, '');
    return { id: target, fetch: { type: sourceType }, files: [file] };
  }

  if (!/^[\w-]+\/[\w.-]+$/.test(repository) || repository.endsWith('.')) {
    reject('repository', 'Enter a GitHub repository as owner/repo.');
  }
  const fetch = { type: sourceType, repo: repository };
  if (sourceType === 'github-release-asset') {
    if (!/^[a-z\d._+-]+$/i.test(asset) || asset === '.' || asset === '..') {
      reject('asset', 'Enter the filename published with the release.');
    }
    fetch.asset = asset;
  } else {
    if (!source || /[\\\u0000-\u001f\u007f]/.test(source) ||
        source.split('/').some(part => !part || part === '.' || part === '..')) {
      reject('source', 'Enter a relative file path such as config/settings.json.');
    }
    file.source = source;
  }

  const vendor = { id: repository, depName: repository, fetch, files: [file] };
  if (sourceType === 'github-ref-files') {
    if (!gitRef(ref)) reject('ref', 'Enter the upstream Git ref, such as main.');
    if (!/^[a-f\d]{40}$/i.test(commit)) reject('commit', 'Enter the full 40-character Git commit SHA.');
    return {
      ...vendor, datasource: 'git-refs', packageName: `https://github.com/${repository}`,
      versioning: 'git', currentValue: ref, currentDigest: commit.toLowerCase(),
    };
  }

  if (!gitRef(tag)) reject('tag', 'Enter the GitHub tag, such as v7.0.1.');
  const versioning = tagVersioning(tag);
  const datasource = sourceType === 'github-tagged-files' ? 'github-tags' : 'github-releases';
  return {
    ...vendor, datasource, versioning: versioning ?? 'loose', currentValue: tag,
    ...(versioning ? {} : { trackUpdates: false }),
  };
}

function sameSettings(first, second) {
  return Object.keys(first).length === Object.keys(second).length &&
    Object.entries(first).every(([key, value]) => second[key] === value);
}

function sameSource(first, second) {
  const { files: firstFiles, id: firstId, fetch: firstFetch, ...firstPin } = first;
  const { files: secondFiles, id: secondId, fetch: secondFetch, ...secondPin } = second;
  return firstFetch.type !== 'url-files' &&
    sameSettings(firstFetch, secondFetch) && sameSettings(firstPin, secondPin);
}

function normalizedTarget(target) {
  return target.split('/').filter(part => part && part !== '.').join('/');
}

function targetKey(target) {
  return normalizedTarget(target).toLowerCase();
}

export function isCliDestination(target) {
  return targetKey(target) === cliTarget;
}

function appendTargets(targets, files) {
  for (const { target } of files) {
    const key = targetKey(target);
    if (targets.some(other => key === other || key.startsWith(other + '/') || other.startsWith(key + '/'))) {
      reject('target', `The destination ${target} already overlaps a file in the list.`);
    }
    targets.push(key);
  }
}

function mergeVendor(manifest, entry) {
  const targets = manifest.vendors.flatMap(vendor => vendor.files.map(file => targetKey(file.target)));
  appendTargets(targets, entry.files);
  const vendors = [...manifest.vendors];
  const match = vendors.findIndex(vendor => sameSource(vendor, entry));
  if (match !== -1) {
    const vendor = vendors[match];
    vendors[match] = { ...vendor, files: [...vendor.files, ...entry.files] };
  } else {
    let id = entry.id;
    for (let count = 2; vendors.some(vendor => vendor.id === id); count++) id = `${entry.id}-${count}`;
    vendors.push({ ...entry, id });
  }
  return { ...manifest, vendors };
}

export function addFile(manifest, settings) {
  const { target, sourceType = 'github-tagged-files' } = settings;
  if (!relativePath(target) || reservedTargets.some(path => {
    const lower = target.toLowerCase();
    return lower === path || lower.startsWith(path + '/') || path.startsWith(lower + '/');
  })) {
    reject('target', 'Enter a relative file path that leaves the setup files intact.');
  }
  return mergeVendor(manifest, vendorEntry({ ...settings, sourceType }));
}

function validateImportedVendor(vendor) {
  const text = value => typeof value === 'string' && value.length > 0;
  const invalid = message => { throw new Error(`Source ${vendor?.id ?? '(missing ID)'}: ${message}`); };
  const type = vendor?.fetch?.type;
  const rawFile = type === 'github-tagged-files' || type === 'github-ref-files';
  const release = type === 'github-release-asset';
  if (!text(vendor?.id) || !Array.isArray(vendor.files) || !vendor.files.length) invalid('an ID and a file list are required.');
  if (!rawFile && !release && type !== 'url-files') invalid('unsupported fetch type.');
  if (vendor.trackUpdates !== undefined && typeof vendor.trackUpdates !== 'boolean') {
    invalid('trackUpdates must be a boolean.');
  }
  if (rawFile || release) {
    if (!text(vendor.fetch.repo) || !/^[\w-]+\/[\w.-]+$/.test(vendor.fetch.repo)) invalid('a GitHub repository is required.');
    if (![vendor.datasource, vendor.depName, vendor.versioning, vendor.currentValue].every(text)) {
      invalid('Renovate metadata and the current pin are required.');
    }
  }
  if (type === 'github-ref-files' && !/^[a-f\d]{40}$/i.test(vendor.currentDigest)) invalid('a commit SHA is required.');
  if (release && !text(vendor.fetch.asset)) invalid('an asset filename is required.');
  for (const file of vendor.files) {
    if (!text(file?.target) || !targetKey(file.target) || /^[\/\\]|^[a-z]:|[\\\u0000-\u001f]/i.test(file.target) ||
        file.target.split('/').some(part => ['..', '.git'].includes(part.toLowerCase())) ||
        reservedTargets.some(path => {
          const key = targetKey(file.target);
          return key === path || key.startsWith(path + '/') || path.startsWith(key + '/');
        })) invalid('a relative destination outside the setup files is required.');
    if (file.executable !== undefined && typeof file.executable !== 'boolean') invalid('executable must be a boolean.');
    if (file.archiveMember !== undefined && !validMember(file.archiveMember)) invalid('invalid archiveMember.');
    if (file.archiveDigest !== undefined && (!file.archiveMember || !/^sha256:[a-f\d]{64}$/.test(file.archiveDigest))) {
      invalid('archiveDigest needs an archive member and a SHA-256 digest.');
    }
    if (file.digest !== undefined && !/^sha256:[a-f\d]{64}$/.test(file.digest)) invalid('invalid SHA-256 digest.');
    if (file.checksumUrl !== undefined) {
      let checksum;
      try { checksum = new URL(file.checksumUrl); } catch { invalid('invalid checksumUrl.'); }
      if (type !== 'url-files' || checksum.protocol !== 'https:' || checksum.username || checksum.password) {
        invalid('checksumUrl requires a fixed file and an HTTPS URL without credentials.');
      }
    }
    if (file.maxCheckBytes !== undefined &&
        (type !== 'url-files' || !Number.isSafeInteger(file.maxCheckBytes) || file.maxCheckBytes < 1)) {
      invalid('maxCheckBytes must be a positive integer for a fixed URL.');
    }
    if (file.digestSource !== undefined && (!file.digest || !text(file.digestSource))) invalid('digestSource needs a digest and source URL.');
    if (rawFile && (!text(file.source) || file.source.startsWith('/') || file.source.split('/').includes('..'))) {
      invalid('a relative upstream file is required.');
    }
    if (type === 'url-files') {
      let url;
      try { url = new URL(file.url); } catch { invalid('a download URL is required.'); }
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
          !(file.archiveMember ? file.archiveDigest : file.digest)) {
        invalid('an HTTP(S) download URL without credentials and a SHA-256 digest are required.');
      }
    }
  }
}

export function importManifest(manifest, text) {
  let incoming;
  try {
    try {
      incoming = JSON5.parse(text);
    } catch {
      incoming = load(text, { schema: JSON_SCHEMA });
    }
  } catch {
    throw new Error('Paste or choose a valid YAML or JSON manifest.');
  }
  if (!Array.isArray(incoming?.vendors)) {
    throw new Error('The manifest needs a vendors array with source IDs, fetch types and file targets.');
  }
  incoming.vendors.forEach(validateImportedVendor);
  if (new Set(incoming.vendors.map(vendor => vendor.id)).size !== incoming.vendors.length) {
    throw new Error('The imported manifest has duplicate vendor IDs.');
  }
  appendTargets([], incoming.vendors.flatMap(vendor => vendor.files));
  // Keep imported entries and their identifiers intact.
  const combined = { ...manifest, ...incoming };
  return manifest.vendors.reduce(mergeVendor, combined);
}

function trackedByRenovate(vendor) {
  return vendor.trackUpdates !== false && vendor.depName && vendor.datasource && vendor.currentValue;
}

export function renovateTargets(manifest) {
  return manifest.vendors.filter(trackedByRenovate).flatMap(vendor => vendor.files.map(file => file.target));
}

function withUnambiguousRenovateIds(manifest) {
  const owners = new Map();
  for (const vendor of manifest.vendors) {
    for (const name of [vendor.id, vendor.depName, vendor.packageName]) {
      if (!name) continue;
      if (!owners.has(name)) owners.set(name, vendor);
      else if (owners.get(name) !== vendor) owners.set(name, null);
    }
  }
  const vendors = manifest.vendors.map(vendor => {
    if (!trackedByRenovate(vendor) ||
        (owners.get(vendor.id) === vendor && /^[a-z\d][a-z\d._:/@+-]*$/i.test(vendor.id))) return vendor;

    const base = `vendored-${vendor.id.replace(/[^a-z\d._:/@+-]/gi, '-')}`;
    let id = base;
    for (let suffix = 2; owners.has(id); suffix++) id = `${base}-${suffix}`;
    owners.set(id, vendor);
    return { ...vendor, id };
  });
  return { ...manifest, vendors };
}

export function withCliCopy(manifest, settings, cliTag) {
  if (settings.mode !== 'self-hosted' || !settings.commitCli) return manifest;
  const entry = vendorEntry({
    sourceType: 'github-tagged-files', repository: 'forbish/contractor', tag: cliTag,
    source: 'tools/sync-vendored.py', target: cliTarget, executable: true,
  });
  entry.datasource = 'github-releases';
  const existing = manifest.vendors.find(vendor => vendor.fetch.repo === entry.fetch.repo &&
    vendor.files.some(file => isCliDestination(file.target) && file.source === entry.files[0].source));
  if (!existing) return mergeVendor(manifest, entry);
  if (existing.fetch.type === entry.fetch.type && existing.datasource === entry.datasource) return manifest;
  if (existing.fetch.type !== 'github-ref-files' ||
      existing.datasource !== 'git-refs' || existing.currentValue !== 'main') {
    return mergeVendor(manifest, entry);
  }

  const cli = existing.files.find(file => isCliDestination(file.target));
  const released = { ...entry, files: [cli] };
  if (existing.files.length === 1) {
    return { ...manifest, vendors: manifest.vendors.map(vendor => vendor === existing
      ? { ...released, id: existing.id } : vendor) };
  }
  const vendors = manifest.vendors.map(vendor => vendor === existing
    ? { ...vendor, files: vendor.files.filter(file => file !== cli) } : vendor);
  return mergeVendor({ ...manifest, vendors }, released);
}

export function generateFiles(settings, templates, manifest = addFile({ vendors: [] }, settings)) {
  if (!templates.archiveSupport && manifest.vendors.some(v => v.files.some(f => f.archiveMember))) {
    reject('archiveMember', 'Choose a Contractor release that supports archive members.');
  }
  const { branch, mode } = settings;
  if (!gitRef(branch)) {
    reject('branch', 'Enter the default Git branch, such as main or release/stable.');
  }
  manifest = withCliCopy(manifest, settings, templates.cliTag);
  if (mode === 'self-hosted') manifest = withUnambiguousRenovateIds(manifest);

  // Escape the pattern operator and its escape character before YAML quoting.
  const branchPattern = branch.replace(/[\\+]/g, '\\$&');
  const manifestPath = templates.manifestPath ?? '.github/contractor.json5';
  const files = {
    [manifestPath]: json({ $schema: templates.manifestSchema, ...manifest }),
    [driftPath]: templates.drift.replace('branches: [main]', `branches: [${JSON.stringify(branchPattern)}]`),
  };

  const targets = renovateTargets(manifest);
  if (targets.length === 0) return files;
  if (mode === 'hosted') {
    files[renovatePath] = templates.hosted;
    if (settings.completePr) {
      if (!templates.hostedWorkflow || manifestPath !== '.github/contractor.json5') {
        reject('mode', 'Choose a Contractor release with hosted PR support and the default manifest.');
      }
      if (targets.some(path => /^\.github\//i.test(path))) {
        reject('target', 'Hosted completion cannot update .github files. Use a dedicated workflow or self-hosted Renovate.');
      }
      files[hostedPath] = templates.hostedWorkflow;
    }
  } else if (mode === 'self-hosted') {
    const config = structuredClone(templates.selfHosted);
    const rule = config.packageRules.find(rule => rule.postUpgradeTasks);
    rule.matchFileNames = [manifestPath];
    rule.postUpgradeTasks.fileFilters = [
      manifestPath, ...targets.map(target => normalizedTarget(target).replace(/[\\*?[\]{}()!+#@]/g, '\\$&')),
    ];
    files[renovatePath] = json(config);
    files[runnerPath] = templates.runner;
    files[renovateWorkflowPath] = templates.renovateWorkflow;
  }
  return files;
}
