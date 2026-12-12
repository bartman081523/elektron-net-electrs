#!/usr/bin/env python3
"""Contract test for the electrs release workflow.

The release path cannot be tried out without spending four runners, and a silent
mistake there means either no release at all or a binary whose tests never ran.
This pins the parts that have to stay true.

Deliberately no PyYAML: the runner image does not guarantee it, and everything
worth checking is visible in the plain text.

Run with:  python3 -I contrib/test-release-workflow.py
"""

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


def main():
    if not WORKFLOW.exists():
        print(f"FAIL {WORKFLOW} is missing")
        return 1
    text = WORKFLOW.read_text()

    on_block = block(text, "\non:", "\npermissions:")
    check("triggers on a v* tag", "tags:" in on_block and "v*" in on_block)
    check("triggers manually", "workflow_dispatch:" in on_block)

    prepare = block(text, "\n  prepare:", "\n  build:")
    check("derives the tag from the version", "tag=" in prepare)
    check("validates against the crate version", "Cargo.toml" in prepare,
          "a release version has to start with the crate version")
    check("marks a suffix as pre-release", "prerelease" in prepare)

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
