"""Prepare or check a versioned changelog entry without publishing a release."""

import argparse
import re
from pathlib import Path


HEADING = re.compile(r"^##\s+\[([^\]\n]+)\](?:\s+-\s+\d{4}-\d{2}-\d{2})?[ \t]*$", re.M)
STABLE_TAG = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9._-]*/)*v((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
COMMENT = re.compile(r"<!--.*?-->", re.S)


def version_from_tag(tag):
    match = STABLE_TAG.fullmatch(tag)
    if not match:
        raise ValueError("expected a stable tag such as v1.2.3 or tool/v1.2.3")
    return match[1]


def sections(text):
    return list(HEADING.finditer(text))


def section_body(text, headings, index):
    stop = headings[index + 1].start() if index + 1 < len(headings) else len(text)
    return text[headings[index].end():stop].strip()


def has_changes(body):
    return any(
        line.strip() and not re.match(r"^\s*(?:#|\[[^\]]+\]:)", line)
        for line in COMMENT.sub("", body).splitlines()
    )


def check(text, version):
    headings = sections(text)
    indexes = [index for index, heading in enumerate(headings) if heading[1] == version]
    offset = 1 if headings and headings[0][1] == "Unreleased" else 0
    if indexes != [offset] or not has_changes(section_body(text, headings, offset)):
        raise ValueError(f"expected one non-empty [{version}] section as the newest numbered entry")


def release_notes(text, version):
    headings = sections(text)
    indexes = [i for i, heading in enumerate(headings) if heading[1] == version]
    if len(indexes) != 1:
        raise ValueError("Missing or ambiguous tagged version")
    notes = section_body(text, headings, indexes[0])
    notes = re.sub(r"(?m)^\[[^\]]+\]:[^\n]*$", "", notes).rstrip()
    if not has_changes(notes):
        raise ValueError("Empty managed notes")
    return notes


def drift(text, version, body, footer=""):
    notes = release_notes(text, version)
    if footer:
        notes += "\n\n" + footer

    def normalized(value):
        return "\n".join(line.rstrip() for line in value.splitlines()).rstrip()

    if normalized(notes) != normalized(body):
        raise ValueError("Release body differs from tagged changelog and approved footer")


def prepare(text, tag, previous_tag, repository, generated_notes=""):
    version = version_from_tag(tag)
    if not REPOSITORY.fullmatch(repository):
        raise ValueError("expected GitHub repository in OWNER/REPO form")
    if previous_tag:
        previous = version_from_tag(previous_tag)
        if previous_tag.rpartition("/")[0] != tag.rpartition("/")[0]:
            raise ValueError("previous tag belongs to a different release series")
        if tuple(map(int, version.split("."))) <= tuple(map(int, previous.split("."))):
            raise ValueError("release version must be greater than the previous release")

    headings = sections(text)
    if any(heading[1] == version for heading in headings):
        check(text, version)
        return text
    if not headings or headings[0][1] != "Unreleased" or sum(
        heading[1] == "Unreleased" for heading in headings
    ) != 1:
        raise ValueError("expected one leading [Unreleased] section")

    stop = headings[1].start() if len(headings) > 1 else len(text)
    pending = section_body(text, headings, 0)
    # Preserve link definitions if Unreleased is the only section.
    definitions = "\n".join(line for line in pending.splitlines() if re.match(r"^\[[^\]]+\]:", line))
    pending = re.sub(r"(?m)^\[[^\]]+\]:[^\n]*$", "", pending).strip()
    if not has_changes(pending):
        pending = COMMENT.sub("", generated_notes).strip()
        pending = re.sub(r"(?m)^\*\*Full Changelog\*\*:.*$", "", pending)
        pending = re.split(r"(?m)^##\s+New Contributors\s*$", pending, maxsplit=1)[0]
        pending = re.sub(r"(?m)^##\s+What's Changed\s*$", "", pending)
        pending = re.sub(r"(?m)^(##\s+)", r"#\1", pending).strip()
    if not has_changes(pending):
        raise ValueError("no release changes found in Unreleased or generated notes")

    suffix = text[stop:]
    if definitions:
        suffix = "\n".join(part for part in (suffix.rstrip(), definitions) if part) + "\n"
    updated = f"{text[:headings[0].end()]}\n\n## [{version}]\n\n{pending}\n\n{suffix}"
    compare = f"https://github.com/{repository}/compare"
    uncovered = f"[Unreleased]: {compare}/{tag}...HEAD"
    published = (
        f"[{version}]: {compare}/{previous_tag}...{tag}"
        if previous_tag else f"[{version}]: https://github.com/{repository}/releases/tag/{tag}"
    )
    if re.search(r"(?m)^\[Unreleased\]:", updated):
        updated = re.sub(r"(?m)^\[Unreleased\]:[^\n]*$", f"{uncovered}\n{published}", updated, count=1)
    else:
        updated = updated.rstrip() + f"\n\n{uncovered}\n{published}\n"
    check(updated, version)
    return updated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "check", "drift"))
    parser.add_argument("--tag", required=True)
    parser.add_argument("--changelog", type=Path, default=Path("CHANGELOG.md"))
    parser.add_argument("--previous-tag")
    parser.add_argument("--repository")
    parser.add_argument("--generated-notes", type=Path)
    parser.add_argument("--body", type=Path)
    parser.add_argument("--footer", type=Path)
    args = parser.parse_args()
    try:
        text = args.changelog.read_text(encoding="utf-8")
        if args.operation == "drift":
            if not args.body:
                raise ValueError("--body is required for drift")
            drift(text, version_from_tag(args.tag), args.body.read_text(encoding="utf-8"),
                  args.footer.read_text(encoding="utf-8") if args.footer else "")
        elif args.operation == "check":
            check(text, version_from_tag(args.tag))
        else:
            if not args.repository:
                raise ValueError("--repository is required for preparation")
            notes = args.generated_notes.read_text(encoding="utf-8") if args.generated_notes else ""
            print(prepare(text, args.tag, args.previous_tag, args.repository, notes), end="")
    except (OSError, ValueError) as error:
        parser.exit(1, f"release changelog: {error}\n")


if __name__ == "__main__":
    main()
