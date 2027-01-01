import React, { useEffect, useRef, useState } from 'react';
import Link from '@docusaurus/Link';
import templates from '@generated/contractor-pages/default/wizard.json';
import { addFile, generateFiles, importManifest, isCliDestination, renovateTargets } from './setup.mjs';
import styles from './wizard.module.css';

const sources = {
  'github-tagged-files': { label: 'Git tag', fields: ['repository', 'tag', 'source'] },
  'github-ref-files': { label: 'Git ref', fields: ['repository', 'ref', 'commit', 'source'] },
  'github-release-asset': { label: 'Release asset', fields: ['repository', 'tag', 'asset'] },
  'url-files': { label: 'Direct URL', fields: ['url', 'digest'] },
};

const fields = {
  repository: ['GitHub repository', 'owner/repository'],
  tag: ['Tag', 'v1.2.3'],
  source: ['Path in vendor repository', 'scripts/setup.sh'],
  ref: ['Git ref', 'main'],
  commit: ['Commit SHA', '40 hexadecimal characters'],
  asset: ['Asset filename', 'setup.sh'],
  url: ['Download URL', 'https://example.org/schema.json'],
  digest: ['SHA-256 of the download', '64 hexadecimal characters'],
  archiveMember: ['File inside archive (optional)', 'dist/tool.sh'],
  target: ['Destination in your repository', 'vendor/setup.sh'],
};

const example = {
  repository: 'actions/checkout', tag: 'v7.0.1', source: 'LICENSE', target: 'vendor/checkout-LICENSE',
};
const firstSource = 'github-tagged-files';
const modes = [
  ['hosted', 'Hosted Renovate', 'Renovate opens pin pull requests. Run sync on each PR or enable automatic completion.'],
  ['self-hosted', 'Self-hosted Renovate', 'Your runner includes the new pin, files and checksums in one pull request.'],
  ['manual', 'Manual sync', 'Run Contractor yourself to refresh the files. CI still checks for drift.'],
];

const syncCommand = `(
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

const primary = 'button button--primary';
const secondary = 'button button--secondary';

function CopyButton({ value, label }) {
  const [status, setStatus] = useState('');
  return (
    <button type="button" className={secondary} onClick={async () => {
      try {
        await navigator.clipboard.writeText(value);
        setStatus('Copied');
      } catch {
        setStatus('Select and copy manually');
      }
    }}>{status || label}</button>
  );
}

function ImportDialog({ onImport }) {
  const dialog = useRef(null);
  const [text, setText] = useState('');
  const [error, setError] = useState('');
  const [reading, setReading] = useState(false);

  return <>
    <button type="button" className={secondary} onClick={() => dialog.current.showModal()}>Import existing</button>
    <dialog ref={dialog} className={styles.dialog} aria-labelledby="wizard-import-title">
      <h3 id="wizard-import-title">Import a manifest</h3>
      <p>Choose a JSON, JSON5, JSONC or YAML file, or paste its contents. Export removes comments and formatting.</p>
      <label>Choose a manifest
        <input type="file" onChange={async (event) => {
          const file = event.currentTarget.files[0];
          if (!file) return;
          setReading(true);
          setError('');
          try {
            setText(await file.text());
          } catch {
            setError('Could not read this file.');
          } finally {
            setReading(false);
          }
        }} />
      </label>
      <label>Manifest contents
        <textarea rows={7} value={text} onChange={(event) => setText(event.target.value)} />
      </label>
      {error && <p role="alert" className={styles.error}>{error}</p>}
      <div className={styles.actions}>
        <button type="button" className={secondary} onClick={() => dialog.current.close()}>Cancel</button>
        <button type="button" className={primary} disabled={reading || !text.trim()} onClick={() => {
          try {
            onImport(text);
            setError('');
            setText('');
            dialog.current.close();
          } catch (problem) {
            setError(problem.message);
          }
        }}>Import files</button>
      </div>
    </dialog>
  </>;
}

function GeneratedFiles({ files }) {
  const [path, setPath] = useState(Object.keys(files)[0]);
  const content = files[path];
  function download() {
    const url = URL.createObjectURL(new Blob([content], { type: 'text/plain;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = path.split('/').at(-1);
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }
  return <>
    <p>Save each file at the path shown. Merge changes into any existing configuration before saving.</p>
    <label className={styles.fileSelect}>Generated file
      <select value={path} onChange={(event) => setPath(event.target.value)}>
        {Object.keys(files).map((name) => <option key={name}>{name}</option>)}
      </select>
    </label>
    {path === templates.manifestPath && <p>Keep one manifest and check imported files for lost comments.</p>}
    <pre key={path} aria-label="File contents" tabIndex={0}>{content}</pre>
    <div className={styles.actions}>
      <button type="button" className={secondary} onClick={download}>Download file</button>
      <CopyButton key={path} value={content} label="Copy contents" />
    </div>
  </>;
}

export default function Wizard() {
  const [step, setStep] = useState(0);
  const [manifest, setManifest] = useState({ $schema: templates.manifestSchema, vendors: [] });
  const [source, setSource] = useState(firstSource);
  const [draft, setDraft] = useState({});
  const [error, setError] = useState(null);
  const [mode, setMode] = useState('hosted');
  const [branch, setBranch] = useState('main');
  const [commitCli, setCommitCli] = useState(false);
  const [completePr, setCompletePr] = useState(false);
  const [generated, setGenerated] = useState(null);
  const heading = useRef(null);
  const moved = useRef(false);
  const tracked = renovateTargets(manifest);
  const activeMode = tracked.length ? mode : 'manual';
  const files = manifest.vendors.flatMap((vendor) => vendor.files.map((file) => ({ vendor, file })));
  const sourceFields = [...sources[source].fields, ...(templates.archiveSupport ? ['archiveMember'] : []), 'target'];

  useEffect(() => {
    if (moved.current) {
      heading.current.focus({ preventScroll: true });
      heading.current.scrollIntoView({ block: 'start' });
    }
  }, [step]);

  function go(nextStep) {
    moved.current = true;
    setError(null);
    setStep(nextStep);
  }

  function canDiscard() {
    return !Object.values(draft).some(Boolean) || window.confirm('Discard the file you haven’t added yet?');
  }

  function changeSource(next, values = {}) {
    if (!canDiscard()) return;
    setError(null);
    setSource(next);
    setDraft(values);
  }

  function add(event) {
    event.preventDefault();
    try {
      const values = Object.fromEntries(sourceFields.map((name) => [name, (draft[name] ?? '').trim()]));
      setManifest(addFile(manifest, { ...values, sourceType: source, executable: !!draft.executable }));
      setDraft({});
      setError(null);
    } catch (problem) {
      setError(problem);
      event.currentTarget.elements.namedItem(problem.field)?.focus();
    }
  }

  function remove(file) {
    if (isCliDestination(file.target)) setCommitCli(false);
    setManifest({
      ...manifest,
      vendors: manifest.vendors
        .map((vendor) => ({ ...vendor, files: vendor.files.filter((item) => item !== file) }))
        .filter((vendor) => vendor.files.length),
    });
  }

  function review(event) {
    event.preventDefault();
    try {
      setGenerated(generateFiles({ branch: branch.trim(), mode: activeMode, commitCli, completePr }, templates, manifest));
      go(2);
    } catch (problem) {
      setError(problem);
      event.currentTarget.elements.namedItem(problem.field)?.focus();
    }
  }

  const instructions = {
    hosted: completePr
      ? 'Configure the dedicated GitHub App and its credentials before enabling the completion workflow.'
      : 'Install Mend Renovate and merge the preset. Sync the files on each pin pull request.',
    'self-hosted': 'Use one Renovate runner and set RENOVATE_TOKEN before running the workflow.',
    manual: 'Run sync whenever you want to refresh a file.',
  };

  return <div className={styles.wizard}>
    <ol className={styles.steps} aria-label="Setup progress">
      {['Files', 'Updates', 'Review'].map((label, index) =>
        <li key={label} aria-current={step === index ? 'step' : undefined}><span>{index + 1}</span>{label}</li>)}
    </ol>

    {step === 0 && <>
      <div className={styles.columns}>
        <form className={styles.panel} onSubmit={add}>
          <h2 ref={heading} tabIndex={-1}>Add a file</h2>
          <div className={styles.sourceChoices} role="group" aria-label="File source">
            {Object.entries(sources).map(([key, option]) =>
              <button key={key} type="button" className={secondary} aria-pressed={source === key}
                onClick={() => { if (source !== key) changeSource(key); }}>{option.label}</button>)}
          </div>
          <div className={styles.fields}>
            {sourceFields.map((name) => <label key={name}>{fields[name][0]}
              <input name={name} value={draft[name] ?? ''} placeholder={fields[name][1]} spellCheck={false}
                required={name !== 'archiveMember'} aria-invalid={error?.field === name || undefined}
                onChange={(event) => {
                  setDraft({ ...draft, [name]: event.target.value });
                  setError(null);
                }} />
            </label>)}
          </div>
          <label className={styles.choice}><input type="checkbox" name="executable" checked={!!draft.executable}
            onChange={(event) => setDraft({ ...draft, executable: event.target.checked })} />Make this file executable</label>
          {error && <p className={styles.error} role="alert">{error.message}</p>}
          <div className={styles.actions}>
            <button className={primary} type="submit">Add file</button>
            <button className={secondary} type="button" onClick={() => changeSource(firstSource, example)}>Try an example</button>
          </div>
        </form>

        <section className={styles.panel}>
          <h2>Your manifest</h2>
          <div aria-live="polite">
            {files.length ? <ul className={styles.fileList}>
              {files.map(({ vendor, file }) => <li key={file.target}>
                <div><strong>{file.target}</strong>
                  <small>{file.url || `${vendor.fetch.repo} · ${file.source ?? vendor.fetch.asset} @ ${vendor.currentValue}`}</small>
                  {file.archiveMember && <small>Archive member: {file.archiveMember}</small>}
                  <small>{tracked.includes(file.target) ? 'Renovate tracks this pin' : 'Manual refresh'}</small>
                </div>
                <button className={secondary} type="button" aria-label={`Remove ${file.target}`}
                  onClick={() => remove(file)}>Remove</button>
              </li>)}
            </ul> : <p>Add a file or import a manifest to see what Contractor will maintain.</p>}
          </div>
          <ImportDialog onImport={(text) => setManifest(importManifest(manifest, text))} />
        </section>
      </div>
      <div className={styles.actions}>
        <button className={primary} type="button" disabled={!files.length} onClick={() => {
          if (canDiscard()) {
            setDraft({});
            go(1);
          }
        }}>Choose updates</button>
      </div>
    </>}

    {step === 1 && <form onSubmit={review}>
      <div className={styles.columns}>
        <section className={styles.panel}>
          <h2 ref={heading} tabIndex={-1}>Who runs sync?</h2>
          {tracked.length ? <fieldset className={styles.modeOptions}>
            <legend className="sr-only">Update mode</legend>
            {modes.map(([key, label, description]) => <label className={styles.choice} key={key}>
              <input type="radio" name="mode" value={key} checked={activeMode === key} onChange={() => setMode(key)} />
              <span><strong>{label}</strong><small>{description}</small></span>
            </label>)}
          </fieldset> : <p>These files need manual sync. There are no pins for Renovate to track.</p>}
          {activeMode === 'hosted' && templates.hostedWorkflow && <label className={styles.choice}>
            <input type="checkbox" checked={completePr} onChange={(event) => setCompletePr(event.target.checked)} />
            Complete pin pull requests automatically with a GitHub App
          </label>}
          {activeMode === 'self-hosted' && <label className={styles.choice}>
            <input type="checkbox" checked={commitCli} onChange={(event) => setCommitCli(event.target.checked)} />
            Keep a tracked CLI copy in <code>vendor/vendored/</code>
          </label>}
        </section>
        <section className={styles.panel}>
          <h2>Repository settings</h2>
          <label>Default branch<input name="branch" required value={branch} aria-invalid={!!error}
            onChange={(event) => { setBranch(event.target.value); setError(null); }} /></label>
          <p>The drift check runs on pull requests and pushes to this branch.</p>
          <p>{instructions[activeMode]}</p>
          <Link to={`/updates/#${{ hosted: 'hosted-renovate', 'self-hosted': 'self-hosted-renovate', manual: 'manual-sync' }[activeMode]}`}>
            Update mode instructions
          </Link>
          {activeMode === 'hosted' && completePr && <p><Link to="/updates/#hosted-writer">GitHub App setup and restrictions</Link></p>}
          {error && <p className={styles.error} role="alert">{error.message}</p>}
        </section>
      </div>
      <div className={styles.actions}>
        <button className={secondary} type="button" onClick={() => go(0)}>Back to files</button>
        <button className={primary} type="submit">Review files</button>
      </div>
    </form>}

    {step === 2 && <>
      <section className={styles.panel}>
        <h2 ref={heading} tabIndex={-1}>Review your configuration</h2>
        <GeneratedFiles files={generated} />
      </section>
      <section className={styles.panel}>
        <h2>Run the first sync</h2>
        <p>From your repository root, run this in a POSIX shell with Python 3.12 and curl.</p>
        <pre aria-label="First sync command" tabIndex={0}>{syncCommand}</pre>
        <CopyButton value={syncCommand} label="Copy command" />
        <p className={styles.commitNote}>Review the diff, then commit your configuration, synced files and manifest together.</p>
      </section>
      <button className={secondary} type="button" onClick={() => go(1)}>Change settings</button>
    </>}
  </div>;
}
