"""Generate the release-pinned templates used by the setup wizard."""

import argparse
import json
import re
import runpy
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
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
    print(json.dumps(templates))


if __name__ == "__main__":
    main()
