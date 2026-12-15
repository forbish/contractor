import { addFile, generateFiles, importManifest, isCliDestination, renovateTargets, withCliCopy } from './setup.mjs';

const theme = document.querySelector('#theme');
const themeKey = 'vendored-theme';
const systemTheme = matchMedia('(prefers-color-scheme: dark)');
const page = document.documentElement;
try {
  const saved = localStorage.getItem(themeKey);
  if (saved === 'light' || saved === 'dark') page.dataset.theme = saved;
} catch {
  // Theme selection still works if the browser blocks storage.
}

function updateThemeButton() {
  const current = page.dataset.theme ?? (systemTheme.matches ? 'dark' : 'light');
  const next = current === 'dark' ? 'light' : 'dark';
  theme.dataset.current = current;
  theme.dataset.next = next;
  theme.title = `Switch to ${next} mode`;
  theme.setAttribute('aria-label', theme.title);
}

updateThemeButton();
theme.hidden = false;
systemTheme.addEventListener('change', updateThemeButton);
theme.addEventListener('click', () => {
  page.dataset.theme = theme.dataset.next;
  updateThemeButton();
  try {
    localStorage.setItem(themeKey, page.dataset.theme);
  } catch {
    // Leave the selected theme active for this page.
  }
});

const form = document.querySelector('#setup');
const sourceType = form.elements.sourceType;
const sourceFields = form.querySelectorAll('[data-sources]');
const commitCli = document.querySelector('#commit-cli');
const table = document.querySelector('#manifest-table');
const rows = document.querySelector('#manifest-rows');
const emptyList = document.querySelector('#manifest-empty');
const editStatus = document.querySelector('#edit-status');
const manifestText = document.querySelector('#manifest-text');
const manifestFile = document.querySelector('#manifest-file');
const importStatus = document.querySelector('#import-status');
const files = document.querySelector('#files');
const output = document.querySelector('#output');
const outputPath = document.querySelector('#output-path');
const status = document.querySelector('#status');
const copy = document.querySelector('#copy');
const download = document.querySelector('#download');
const modeFiles = document.querySelector('#mode-files');
const syncHelp = document.querySelector('#sync-help');
const syncCommand = document.querySelector('#sync-command');
const help = document.querySelector('#mode-help');
const helpLink = help.querySelector('a');
const modeInstructions = {
  manual: {
    files: 'Use the manifest and drift check shown in Preview.',
    help: 'Run sync yourself when an upstream changes. Update GitHub pins first, and review any changes to direct URL files and their checksums.',
    section: 'manual-sync',
  },
  hosted: {
    files: 'Merge the generated Renovate preset into your existing Renovate config or add the config if it is missing.',
    help: 'Install the Mend Renovate GitHub App and grant it access to this repository. When Renovate opens a pin PR, run sync on the PR branch and commit the refreshed files.',
    section: 'hosted-renovate',
  },
  'self-hosted': {
    files: 'Merge the generated Renovate rule into your repo config. Add or merge the runner config and the Renovate workflow shown in Preview.',
    help: 'Set the RENOVATE_TOKEN repository secret and run the Renovate workflow from the default branch. It installs the pinned CLI in the runner environment and uses it to refresh files in Renovate PRs.',
    section: 'self-hosted-renovate',
  },
};
const templates = JSON.parse(document.querySelector('#wizard-templates').textContent);
const temporarySync = `(
  set -e
  runtime=$(mktemp -d)
  trap 'rm -rf -- "$runtime"' EXIT
  python3 -m venv "$runtime/venv"
  curl -fsSL '${templates.cliUrl}' -o "$runtime/sync-vendored.py"
  curl -fsSL '${templates.cliUrl.replace("/tools/sync-vendored.py", "/requirements.txt")}' -o "$runtime/requirements.txt"
  "$runtime/venv/bin/python" -m pip install -r "$runtime/requirements.txt"
  "$runtime/venv/bin/python" "$runtime/sync-vendored.py" --root .
  "$runtime/venv/bin/python" "$runtime/sync-vendored.py" --root . --check
)`;
let manifest = { $schema: templates.manifestSchema, vendors: [] };
let manifestEdited = false;
let generated = {};
let selected = '.github/contractor.json5';

function paintOutput(value) {
  output.replaceChildren();
  let start = 0;
  for (const match of value.matchAll(/"(?:[^"\\]|\\.)*"(:)?/g)) {
    output.append(value.slice(start, match.index));
    const token = document.createElement('span');
    token.className = match[1] ? 'key' : 'value';
    token.textContent = match[0];
    output.append(token);
    start = match.index + match[0].length;
  }
  output.append(value.slice(start));
}

function selectFile(path) {
  selected = path;
  for (const button of files.children) {
    button.setAttribute('aria-pressed', String(button.dataset.path === path));
  }
  outputPath.textContent = path;
  paintOutput(generated[path]);
  status.textContent = '';
}

function readSettings() {
  return Object.fromEntries(
    Array.from(new FormData(form), ([key, value]) => [key, value.trim()]),
  );
}

function renderManifestTable(current) {
  rows.replaceChildren();
  for (const vendor of current.vendors) {
    for (const file of vendor.files) {
      const row = rows.insertRow();
      const target = document.createElement('th');
      target.scope = 'row';
      target.textContent = file.target;
      row.append(target);
      row.insertCell().textContent = file.url ??
        [vendor.fetch.repo, file.source ?? vendor.fetch.asset].filter(Boolean).join(' / ');
      const pin = vendor.currentDigest ?? vendor.currentValue ?? (file.digest ? 'SHA-256' : '');
      row.insertCell().textContent = vendor.trackUpdates === false ? pin + ' (manual updates)' : pin;
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = 'Remove';
      remove.setAttribute('aria-label', `Remove ${file.target}`);
      remove.addEventListener('click', () => {
        const index = row.sectionRowIndex;
        if (isCliDestination(file.target)) form.elements.commitCli.checked = false;
        manifest = { ...manifest, vendors: manifest.vendors.map(entry => entry.files.includes(file)
          ? { ...entry, files: entry.files.filter(item => item !== file) }
          : entry).filter(entry => entry.files.length) };
        manifestChanged(`Removed ${file.target} from the list.`);
        const next = rows.rows[Math.min(index, rows.rows.length - 1)];
        (next?.querySelector('button') ?? form.elements.target).focus();
      });
      row.insertCell().append(remove);
    }
  }
  table.hidden = rows.rows.length === 0;
  emptyList.hidden = !table.hidden;
}

function render() {
  commitCli.hidden = form.elements.mode.value !== 'self-hosted';
  form.elements.commitCli.disabled = commitCli.hidden;
  const settings = readSettings();
  for (const field of sourceFields) {
    field.hidden = !field.dataset.sources.split(' ').includes(settings.sourceType);
  }
  const manualOnly = !settings.commitCli && !renovateTargets(manifest).length &&
    (manifestEdited || settings.sourceType === 'url-files');
  const mode = manualOnly ? 'manual' : settings.mode;
  const instructions = modeInstructions[mode];
  modeFiles.textContent = instructions.files;
  syncHelp.textContent = 'From the repo root, run this one-off sync. Python 3.12 is recommended, and Python 3.10 is the minimum. The command uses the same pinned CLI as the Action.';
  syncCommand.textContent = temporarySync;
  help.textContent = instructions.help;
  helpLink.hash = instructions.section;
  help.append(' ', helpLink);
  files.replaceChildren();
  try {
    renderManifestTable(withCliCopy(manifest, settings, templates.cliTag));
    if (!manifestEdited && !settings.commitCli) throw new Error('Add a file or import your manifest to generate setup files.');
    generated = generateFiles(settings, templates, manifest);
  } catch (error) {
    renderManifestTable(manifest);
    generated = {};
    outputPath.textContent = '';
    output.textContent = error.message;
    status.textContent = '';
    copy.disabled = download.disabled = true;
    return;
  }

  const paths = Object.keys(generated);
  for (const path of paths) {
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.path = path;
    button.textContent = path.split('/').pop();
    button.addEventListener('click', () => selectFile(path));
    files.append(button);
  }
  selectFile(paths.includes(selected) ? selected : paths[0]);
  copy.disabled = download.disabled = false;
}

function manifestChanged(message) {
  manifestEdited = true;
  render();
  editStatus.textContent = message;
}

form.addEventListener('submit', event => {
  event.preventDefault();
  form.querySelector('[aria-invalid]')?.removeAttribute('aria-invalid');
  const settings = readSettings();
  try {
    manifest = addFile(manifest, settings);
    manifestChanged(`Added ${settings.target}.`);
  } catch (error) {
    editStatus.textContent = error.message;
    if (error.field) {
      const input = form.elements[error.field];
      input.setAttribute('aria-invalid', 'true');
      input.focus();
    }
  }
});

function loadManifest(text) {
  try {
    manifest = importManifest(manifest, text);
    manifestChanged('');
    importStatus.textContent = 'Manifest imported.';
  } catch (error) {
    importStatus.textContent = error.message;
  }
}

document.querySelector('#import-manifest').addEventListener('click', () => loadManifest(manifestText.value));
manifestFile.addEventListener('change', async () => {
  if (!manifestFile.files.length) return;
  try {
    loadManifest(await manifestFile.files[0].text());
  } catch {
    importStatus.textContent = 'Could not read the selected file.';
  }
  manifestFile.value = '';
});

form.addEventListener('input', event => {
  event.target.removeAttribute('aria-invalid');
  if (['branch', 'mode', 'commitCli'].includes(event.target.name)) render();
});
sourceType.addEventListener('change', render);
sourceType.disabled = false;
copy.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(generated[selected]);
    status.textContent = 'Copied.';
  } catch {
    status.textContent = 'Clipboard unavailable. Select the preview text or download the file.';
  }
});
download.addEventListener('click', () => {
  const file = new Blob([generated[selected]], { type: 'text/plain;charset=utf-8' });
  const link = document.createElement('a');
  link.href = URL.createObjectURL(file);
  link.download = selected.split('/').pop();
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  status.textContent = `Save to ${selected}.`;
});

render();
