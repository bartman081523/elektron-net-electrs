#!/usr/bin/env python3
"""Contract test for the electrs release workflow.

The release path cannot be tried out without spending four runners, and a silent
mistake there means either no release at all or a binary whose tests never ran.
This pins the parts that have to stay true.

Deliberately no PyYAML: the runner image does not guarantee it, and everything
worth checking is visible in the plain text.

Run with:  python3 -I contrib/test-release-workflow.py
"""

import fnmatch
import pathlib
import sys

WORKFLOW = pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows" / "release.yml"

failures = []


def check(name, condition, detail=""):
    if condition:
        print(f"ok   {name}")
    else:
        print(f"FAIL {name}{': ' + detail if detail else ''}")
        failures.append(name)


def block(text, start, end):
    a = text.find(start)
    if a < 0:
        return ""
    b = text.find(end, a + len(start))
    return text[a:b] if b > 0 else text[a:]


def check_prerelease_rule(prepare):
    """Evaluate the workflow's own suffix rule against a table of versions.

    The rule decides whether a release is published as a pre-release, and that
    decides whether `releases/latest` resolves at all. It once treated every
    suffix as a pre-release, so the fork's own "-e1" release was invisible to
    anything asking for the latest build. A grep for the word "prerelease"
    would not have noticed; evaluating the arms does.

    The arms are parsed out of the workflow and matched here instead of being
    piped through `bash`: on windows-latest `bash` on PATH is the WSL launcher,
    which exits 1 with "Windows Subsystem for Linux has no installed
    distributions" before it reads the script. The first version of this test
    did shell out and failed the Windows job for that reason alone, while the
    rule under test was fine. Parsing still reads the shipped arms rather than a
    copy of them, without depending on which bash a runner exposes.
    """
    marker = block(prepare, "# PRE-RELEASE-MARKER-BEGIN", "# PRE-RELEASE-MARKER-END")
    if not marker.strip():
        check("the pre-release rule is marked for extraction", False,
              "wrap the rule in PRE-RELEASE-MARKER-BEGIN/END so this test can run it")
        return

    lines = marker.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body = [line[10:] if line.startswith(" " * 10) else line.strip()
            for line in lines if not line.lstrip().startswith("#")]
    joined = "\n".join(body)

    if "case " not in joined or "esac" not in joined:
        check("the pre-release rule is a case statement", False,
              "this test reads the case arms; another shape needs a new test")
        return

    # `*-rc*|*-alpha*|*-beta*) prerelease=true ;;` -> ([patterns], "true")
    arms = []
    for line in body:
        stripped = line.strip()
        if ")" not in stripped or "prerelease=" not in stripped:
            continue
        patterns, _, action = stripped.partition(")")
        value = action.split(";;")[0].partition("prerelease=")[2].strip()
        arms.append(([p.strip() for p in patterns.split("|")], value))

    if not arms:
        check("the pre-release rule has matchable arms", False,
              "no `<pattern>) prerelease=<bool> ;;` arm was found")
        return

    def evaluate(version):
        for patterns, value in arms:
            if any(fnmatch.fnmatchcase(version, p) for p in patterns):
                return value
        return "<no arm matched>"

    cases = [
        # (version, expected pre-release, why it is in the table)
        ("0.10.10-e1", "false", "the fork's own release counter is a final release"),
        ("0.10.11-e2", "false", "a second fork release is still final"),
        ("0.10.10", "false", "an unadorned version is final"),
        ("0.10.10-rc1", "true", "an rc is a pre-release"),
        ("0.10.10-alpha1", "true", "an alpha is a pre-release"),
        ("0.10.10-beta2", "true", "a beta is a pre-release"),
    ]
    for version, expected, why in cases:
        got = evaluate(version)
        check(f"pre-release rule: {version} -> {expected}", got == expected,
              f"got {got!r} - {why}")


def main():
    if not WORKFLOW.exists():
        print(f"FAIL {WORKFLOW} is missing")
        return 1
    text = WORKFLOW.read_text(encoding="utf-8")

    on_block = block(text, "\non:", "\npermissions:")
    check("triggers on a v* tag", "tags:" in on_block and "v*" in on_block)
    check("triggers manually", "workflow_dispatch:" in on_block)

    prepare = block(text, "\n  prepare:", "\n  build:")
    check("derives the tag from the version", "tag=" in prepare)
    check("validates against the crate version", "Cargo.toml" in prepare,
          "a release version has to start with the crate version")
    # The suffix rule is executed, not grepped: a check for the word
    # "prerelease" passes on any wording and pins nothing.
    check_prerelease_rule(prepare)

    build = block(text, "\n  build:", "\n  release:")
    # One native job per target: RocksDB compiles a lot of C++, and a cross
    # toolchain would not pick up the CXXFLAGS fix in .cargo/config.toml.
    for target in ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu",
                   "aarch64-apple-darwin", "x86_64-apple-darwin",
                   "x86_64-pc-windows-msvc"):
        check(f"builds {target}", target in build)
    check("no cross compile", "cross build" not in build.lower())
    check("binds the cstdint fix", ".cargo/config.toml" in text,
          "RocksDB needs `-include cstdint` on GCC 15+, see .cargo/config.toml")
    # A tag must never ship a binary whose tests did not run in the same job.
    check("checks formatting before the build", "cargo fmt" in build)
    check("tests before the build", "cargo test" in build)
    check("lints before the build", "cargo clippy" in build)
    check("builds in release mode", "cargo build --release" in build)

    # A retired runner label matches no runner: the job is cancelled before its
    # first step, with no log and no error message that names the cause. That is
    # how macos-14 failed on 2026-12-12 (run 48969997131). The labels below are
    # the ones GitHub has retired; the check names the replacement in the detail.
    retired = {
        "macos-13": "macos-15-intel",
        "macos-14": "macos-15 (arm64) or macos-15-intel (x86_64)",
    }
    for label, replacement in retired.items():
        code = "\n".join(
            line for line in build.splitlines() if not line.lstrip().startswith("#")
        )
        check(
            f"does not pin the retired runner {label}",
            label not in code,
            f"a retired label cancels the job before it starts; use {replacement}",
        )

    release = text[text.find("\n  release:"):]
    check("publishes with gh release", "gh release" in release)
    check("uploads checksums", "SHA256SUMS" in release)

    # The dry run exists so the matrix can be proven without publishing. If the
    # gate ever disappears, a test tag publishes six binaries nobody reviewed —
    # and a published tag cannot be unpublished silently.
    check("a dry run does not publish", "inputs.dry_run != true" in release,
          "the release job must be skipped when dry_run is set")
    check("the dry run input exists", "dry_run:" in on_block,
          "without the input the gate has nothing to compare against")

    if failures:
        print(f"\n{len(failures)} check(s) failed")
        return 1
    print("\nthe release workflow contract holds")
    return 0


if __name__ == "__main__":
    sys.exit(main())
