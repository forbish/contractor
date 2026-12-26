import { addFile, generateFiles, importManifest, isCliDestination, renovateTargets } from './setup.mjs';

const templates = JSON.parse(document.querySelector('#wizard-templates').textContent);
const temporarySync = `(
  set -e
  runtime=$(mktemp -d)
  trap 'rm -rf -- "$runtime"' EXIT
  python3 -m venv "$runtime/venv"
  curl -fsSL '${templates.cliUrl}' -o "$runtime/sync-vendored.py"
  curl -fsSL '${templates.cliUrl.replace('/tools/sync-vendored.py', '/requirements.txt')}' -o "$runtime/requirements.txt"
  "$runtime/venv/bin/python" -m pip install -r "$runtime/requirements.txt"
  "$runtime/venv/bin/python" "$runtime/sync-vendored.py" --root .
  "$runtime/venv/bin/python" "$runtime/sync-vendored.py" --root . --check
)`;
const el = (id) => document.getElementById(id);
const entry = el('entry');
const radios = [...document.querySelectorAll('[name=mode]')];
let manifest = { $schema: templates.manifestSchema, vendors: [] };
const sources = [...document.querySelectorAll('[data-type]')];
const exampleSource = sources[0];
let currentSource = exampleSource;
let dirty = false;

const hints = {
  repository: ['GitHub repository', 'owner/repository'],
  tag: ['Tag', 'v1.2.3'],
  source: ['Path in vendor repository', 'scripts/setup.sh'],
  target: ['Destination in your repository', 'vendor/setup.sh'],
  ref: ['Git ref', 'main'],
  commit: ['Commit SHA', '40 hexadecimal characters'],
  asset: ['Asset filename', 'setup.sh'],
  url: ['Download URL', 'https://example.org/schema.json'],
  digest: ['SHA-256 of the download', '64 hexadecimal characters'],
  archiveMember: ['File inside archive (optional)', 'dist/tool.sh'],
};
const make = (tag, text, cls) => {
  const n = document.createElement(tag);
  n.textContent = text;
  if (cls) n.className = cls;
  return n;
};
for (const button of sources) {
  button.onclick = () => {
    if (button !== currentSource && confirmDiscard()) chooseSource(button);
  };
}
function confirmDiscard() {
  return !dirty || confirm('Discard the file you haven’t added yet?');
}
function chooseSource(button) {
  currentSource = button;
  dirty = false;
  entry.reset();
  el('err').textContent = '';
  el('tip').textContent = button.dataset.tip;
  el('fields').replaceChildren();
  sources.forEach((source) => source.setAttribute('aria-pressed', source === button));
  const fields = button.dataset.fields.split(' ');
  if (templates.archiveSupport) fields.push('archiveMember');
  for (const name of [...fields, 'target']) {
    const [label, sample] = hints[name],
      l = make('label', label),
      input = document.createElement('input');
    if (!['repository', 'ref', 'tag'].includes(name)) l.className = 'wide';
    input.name = name;
    input.placeholder =
      button.dataset.type === 'url-files' && name === 'target' ? 'vendor/schema.json' : sample;
    input.required = name !== 'archiveMember';
    input.spellcheck = false;
    l.append(input);
    el('fields').append(l);
  }
}
entry.oninput = (e) => {
  dirty = true;
  e.target.removeAttribute('aria-invalid');
  el('err').textContent = '';
};
el('clear').onclick = () => chooseSource(currentSource);
el('example').onclick = () => {
  if (!confirmDiscard()) return;
  chooseSource(exampleSource);
  Object.entries({
    repository: 'actions/checkout',
    tag: 'v7.0.1',
    source: 'LICENSE',
    target: 'vendor/checkout-LICENSE',
  }).forEach(([k, v]) => (entry.elements[k].value = v));
  dirty = true;
  entry.elements.target.focus();
};
entry.onsubmit = (e) => {
  e.preventDefault();
  try {
    manifest = addFile(manifest, {
      ...Object.fromEntries(Array.from(new FormData(entry), ([key, value]) => [key, value.trim()])),
      sourceType: currentSource.dataset.type,
    });
    chooseSource(currentSource);
    renderManifest();
    if (matchMedia('(max-width: 820px)').matches) el('next').scrollIntoView({ block: 'nearest' });
  } catch (x) {
    el('err').textContent = x.message;
    entry.elements[x.field]?.setAttribute('aria-invalid', 'true');
    entry.elements[x.field]?.focus();
  }
};
el('open').onclick = () => el('importer').showModal();
el('close').onclick = () => el('importer').close();
el('upload').onchange = async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  el('import').disabled = true;
  try {
    el('paste').value = await file.text();
    el('problem').textContent = '';
  } catch {
    el('problem').textContent = 'Could not read this file.';
  } finally {
    el('import').disabled = false;
    e.target.value = '';
  }
};
el('import').onclick = () => {
  try {
    manifest = importManifest(manifest, el('paste').value);
    renderManifest();
    el('importer').close();
    for (const id of ['paste', 'upload']) el(id).value = '';
    el('problem').textContent = '';
  } catch (x) {
    el('problem').textContent = x.message;
  }
};
function renderManifest() {
  const list = el('list'),
    tracked = renovateTargets(manifest);
  list.replaceChildren();
  let count = 0;
  for (const vendor of manifest.vendors)
    for (const file of vendor.files) {
      count++;
      const row = make('div', '', 'row item'),
        details = make('div', ''),
        remove = make('button', 'Remove', 'link');
      remove.setAttribute('aria-label', 'Remove ' + file.target);
      details.append(
        make('strong', file.target),
        make(
          'small',
          file.url ||
            vendor.fetch.repo +
              ' / ' +
              (file.source ?? vendor.fetch.asset) +
              ' @ ' +
              vendor.currentValue +
              (vendor.currentDigest ? ' (' + vendor.currentDigest.slice(0, 10) + ')' : ''),
        ),
        ...(file.archiveMember ? [make('small', 'Archive member: ' + file.archiveMember)] : []),
        make('small', tracked.includes(file.target) ? 'Renovate can track this pin' : 'Manual refresh'),
      );
      remove.onclick = () => {
        if (isCliDestination(file.target)) el('cli').checked = false;
        const index = Array.from(list.children).indexOf(row);
        manifest = {
          ...manifest,
          vendors: manifest.vendors
            .map((a) => ({ ...a, files: a.files.filter((f) => f !== file) }))
            .filter((a) => a.files.length),
        };
        renderManifest();
        (
          list.children[Math.min(index, list.children.length - 1)]?.querySelector('button') ??
          entry.elements.target
        ).focus();
      };
      row.append(details, remove);
      list.append(row);
    }
  document.querySelector('.count').textContent = count;
  el('next').disabled = !count;
  el('empty').hidden = count > 0;
  el('tracked').textContent = tracked.length
    ? 'Renovate can track ' +
      tracked.length +
      ' of ' +
      count +
      (count === 1 ? ' file. ' : ' files. ') +
      (count > tracked.length ? 'Refresh the remaining files manually.' : '')
    : 'These files need an explicit sync. There are no pins for Renovate to track.';
  for (const r of radios) r.parentElement.hidden = !tracked.length;
}
function showStep(n) {
  ['one', 'two', 'three'].forEach((id, i) => (el(id).hidden = i !== n));
  document.querySelectorAll('.steps span').forEach((s, i) => {
    s.classList.toggle('active', i === n);
    s.setAttribute('aria-current', i === n ? 'step' : 'false');
  });
  el('title').textContent = [
    'Which files should Contractor maintain?',
    renovateTargets(manifest).length ? 'How should updates arrive?' : 'Set up manual sync',
    'Review your setup',
  ][n];
  el('lead').textContent = [
    'Choose files from third-party vendors and tell Contractor where they belong in your repository.',
    renovateTargets(manifest).length
      ? 'Choose how Renovate and Contractor work together after your first sync.'
      : 'Choose where CI should check your files after the first sync.',
    'Everything is generated locally. Nothing has been written to your repository.',
  ][n];
  if (document.activeElement !== document.body) el('title').focus({ preventScroll: true });
  scrollTo(0, 0);
}
const mode = () => (renovateTargets(manifest).length ? radios.find((r) => r.checked).value : 'manual');
function explain() {
  const section = { hosted: 'hosted-renovate', 'self-hosted': 'self-hosted-renovate', manual: 'manual-sync' }[
    mode()
  ];
  el('help').hash = section;
  el('issue').textContent = '';
  el('cliBox').hidden = mode() !== 'self-hosted';
  el('completeBox').hidden = mode() !== 'hosted' || !templates.hostedWorkflow;
  el('needs').textContent = {
    hosted: 'Install Mend Renovate and merge the preset into your config. ' +
      (el('completePr').checked
        ? 'Install the dedicated writer App and configure CONTRACTOR_APP_CLIENT_ID and CONTRACTOR_APP_PRIVATE_KEY before enabling the completion workflow.'
        : 'Run sync on each pin PR and commit the refreshed files and checksums.'),
    'self-hosted':
      'Use one Renovate runner. The generated workflow supplies the CLI. Set RENOVATE_TOKEN as an Actions secret before running it.',
    manual: 'No Renovate configuration is needed. Run sync when you want to refresh a file.',
  }[mode()];
}
el('completePr').onchange = explain;
radios.forEach((r) => (r.onchange = explain));
el('next').onclick = () => {
  if (confirmDiscard()) {
    chooseSource(currentSource);
    explain();
    showStep(1);
  }
};
el('back').onclick = () => showStep(0);
el('change').onclick = () => showStep(1);
function copyText(btn, value) {
  btn.onclick = async () => {
    try {
      await navigator.clipboard.writeText(value);
      btn.textContent = 'Copied';
    } catch {
      btn.textContent = 'Select and copy manually';
    }
  };
}
el('generate').onclick = () => {
  try {
    const files = generateFiles(
      { branch: el('branch').value.trim(), mode: mode(), commitCli: el('cli').checked, completePr: el('completePr').checked },
      templates,
      manifest,
    );
    el('issue').textContent = '';
    el('paths').replaceChildren();
    for (const [path, content] of Object.entries(files)) {
      const b = make('button', path);
      el('paths').append(b);
      b.onclick = () => {
        for (const child of el('paths').children) child.setAttribute('aria-pressed', child === b);
        el('out').textContent = content;
        el('out').scrollTop = 0;
        el('advice').textContent =
          path === templates.manifestPath
            ? 'Keep one manifest. Compare imports with the original before replacing it. Export removes comments. Update self-hosted path filters if you keep a different filename.'
            : path.endsWith('.yml')
              ? 'Add this workflow once. Reconcile any existing workflow before saving.'
              : 'Merge these settings into your existing configuration. Preserve unrelated rules.';
        el('copy').textContent = 'Copy contents';
        copyText(el('copy'), content);
        el('download').onclick = () => {
          const a = document.createElement('a');
          a.href = URL.createObjectURL(new Blob([content]));
          a.download = path.split('/').pop();
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href), 5000);
        };
      };
    }
    el('paths').firstChild.click();
    el('cmd').textContent = temporarySync;
    el('copySync').textContent = 'Copy command';
    copyText(el('copySync'), temporarySync);
    el('finish').textContent =
      'Commit the manifest with its checksums, the synced files and the setup changes together. ' +
      el('needs').textContent;
    showStep(2);
  } catch (x) {
    el('issue').textContent = x.message;
    if (x.field === 'branch') el('branch').focus();
  }
};
chooseSource(exampleSource);
renderManifest();
showStep(0);
for (const id of ['example', 'add', 'clear', 'open']) el(id).disabled = false;
