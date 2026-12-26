"""Build the setup wizard and user manual for GitHub Pages."""

import argparse
import json
import re
import runpy
import shutil
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--ref", help="Published commit of the Action and CLI")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    installer = runpy.run_path(str(root / "tools/sync-vendored.py"))
    examples = root / "examples"
    bootstrap_ref = installer["VENDORED_ACTION_REF"]
    cli_ref = args.ref or bootstrap_ref
    if not re.fullmatch(r"[a-f0-9]{40}", cli_ref):
        parser.error("--ref must be a full Git commit SHA")
    drift = installer["BOOTSTRAP_WORKFLOW"].replace(bootstrap_ref, cli_ref)
    if "branches: [main]" not in drift:
        raise ValueError("The wizard must be updated to support the installer workflow's branch filter")

    templates = {
        # v1.0.0 discovers the old filename and also accepts strict JSON in it.
        "manifestPath": "contractor.yml" if installer["VENDORED_RELEASE_TAG"] == "v1.0.0" and cli_ref == bootstrap_ref else installer["MANIFEST_PATH"].as_posix(),
        "manifestSchema": installer["MANIFEST_SCHEMA"],
        "drift": drift,
        "cliTag": installer["VENDORED_RELEASE_TAG"],
        "cliUrl": f"https://raw.githubusercontent.com/forbish/contractor/{cli_ref}/tools/sync-vendored.py",
        "hosted": installer["BOOTSTRAP_RENOVATE"],
        "selfHosted": json.loads((examples / "renovate.json5").read_text(encoding="utf-8")),
        "runner": (examples / "renovate-runner.json").read_text(encoding="utf-8"),
        "renovateWorkflow": (examples / "renovate-workflow.yml.in").read_text(encoding="utf-8").replace(
            "VENDORED_CLI_REF", cli_ref
        ),
    }
    # Never offer a writer from a release that predates the hosted sub-action.
    release = tuple(map(int, installer["VENDORED_RELEASE_TAG"].removeprefix("v").split(".")))
    templates["archiveSupport"] = release > (1, 0, 19) or bool(args.ref and cli_ref != bootstrap_ref)
    if release > (1, 0, 15) or (args.ref and cli_ref != bootstrap_ref):
        templates["hostedWorkflow"] = (examples / "hosted-workflow.yml.in").read_text(
            encoding="utf-8"
        ).replace("CONTRACTOR_REF", cli_ref)
    site = root / "site"
    html = (site / "index.html").read_text(encoding="utf-8")
    styles = (site / "style.css").read_text(encoding="utf-8")
    theme = (site / "theme.js").read_text(encoding="utf-8")
    style_tag = f"<style>\n{styles}</style>"
    theme_tag = f"<script>\n{theme}</script>"
    setup = (site / "setup.mjs").read_text(encoding="utf-8")
    setup = setup.replace("from 'js-yaml'", "from './yaml.mjs'")
    setup = setup.replace("from 'json5'", "from './json5.mjs'")
    app = (site / "app.mjs").read_text(encoding="utf-8")
    setup_import, _, app_body = app.partition("\n")
    if not setup_import.startswith("import { ") or not setup_import.endswith(" } from './setup.mjs';"):
        raise ValueError("Wizard script no longer starts with its setup import")

    data = json.dumps(templates).replace("<", "\\u003c")
    scripts = (
        f'<script type="application/json" id="wizard-templates">{data}</script>\n'
        f'<script type="module">\n{setup}\n{app_body}</script>'
    )
    html = html.replace("<!-- wizard-styles -->", style_tag).replace("<!-- theme -->", theme_tag)
    html = html.replace("<!-- wizard-app -->", scripts)
    args.output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(root / "assets/contractor.svg", args.output / "contractor.svg")
    json5 = root / "node_modules/json5"
    shutil.copyfile(json5 / "dist/index.min.mjs", args.output / "json5.mjs")
    shutil.copyfile(json5 / "LICENSE.md", args.output / "json5-LICENSE.md")
    yaml = root / "node_modules/js-yaml"
    shutil.copyfile(yaml / "dist/browser/js-yaml.esm.min.mjs", args.output / "yaml.mjs")
    shutil.copyfile(yaml / "dist/browser/js-yaml.esm.min.mjs.map", args.output / "js-yaml.esm.min.mjs.map")
    shutil.copyfile(yaml / "LICENSE", args.output / "yaml-LICENSE.txt")
    (args.output / "index.html").write_text(html, encoding="utf-8")
    guide = (site / "guide.html").read_text(encoding="utf-8")
    (args.output / "guide.html").write_text(
        guide.replace("<!-- wizard-styles -->", style_tag).replace("<!-- theme -->", theme_tag), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
