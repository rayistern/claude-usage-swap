"""GH #285 mend: a person's own rules and links in a mount are respected.

The first #285 change (tests/test_share_claude_md_285.py) shared the user's
`~/.claude/CLAUDE.md` and `~/.claude/rules/` with every mount and taught
doctor_mount to leave a person's real CLAUDE.md alone. Two readers probed it
and found four holes, each locked in here:

  1. a real `rules/` with files in a mount went through the generic real-dir
     merge: files only the mount had were MOVED into `~/.claude/rules` (a rule
     meant for one mount began applying to every session on the machine), and
     on a same-name conflict the mount stayed a real dir whose own session no
     longer saw the moved files. Now nothing in it is moved, deleted or made
     to apply elsewhere; it is reported, not healed;
  2. a mount `CLAUDE.md` / `rules` that was the person's own LIVE link to
     somewhere else was repointed and reported healed. Now it is left and
     reported; a dangling link is still repointed; other entries as before;
  3. only scaffold_mount_dir linked CLAUDE.md at creation — the login-family,
     login-store, `cus add`, `cus init` and account-migration paths linked
     `rules` but not `CLAUDE.md` until a doctor run;
  4. a directory named CLAUDE.md or a file named `rules` got no finding.

Throwaway trees live under $HOME, not /tmp (see the first file's docstring);
override the parent with CUS_TEST_HOME_TMP.

Run standalone:  python3 tests/test_share_claude_md_285_mend.py
Run under pytest: pytest tests/test_share_claude_md_285_mend.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from click.testing import CliRunner

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cus  # noqa: E402
from test_share_claude_md_285 import OWN_MD, SHARED_MD, _Env  # noqa: E402

SHARED_RULE = "rule one\n"          # ~/.claude/rules/style.md, written by _Env
OWN_STYLE = "this mount's style\n"  # same name, different text: the conflict
OWN_ONLY = "only for this mount\n"  # a file ~/.claude/rules does not have


def _tree(root: Path) -> dict[str, str]:
    """Every entry under `root`, lexically: files by content, links by target,
    dirs by marker. Equality of two snapshots = nothing moved, deleted, added
    or rewritten."""
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_symlink():
            out[rel] = f"link:{os.readlink(p)}"
        elif p.is_dir():
            out[rel] = "dir"
        else:
            out[rel] = f"file:{p.read_text()}"
    return out


def _own_rules(mount: Path, conflict: bool) -> Path:
    rules = mount / "rules"
    rules.mkdir()
    (rules / "mine.md").write_text(OWN_ONLY)
    (rules / "nested").mkdir()
    (rules / "nested" / "deep.md").write_text("deep\n")
    if conflict:
        (rules / "style.md").write_text(OWN_STYLE)
    return rules


def _finding(findings: list[dict], entry: str) -> dict:
    hits = [f for f in findings if f["entry"] == entry]
    assert len(hits) == 1, f"exactly one finding for {entry}: {findings}"
    return hits[0]


def _launch_heal_output(name: str, mount: Path) -> str:
    out: list[str] = []
    orig = cus.click.echo
    cus.click.echo = lambda msg=None, **kw: out.append(str(msg))
    try:
        cus._launch_heal_mount(name, mount)
    finally:
        cus.click.echo = orig
    return "\n".join(out)


# --- point 1 ---------------------------------------------------------------

def test_285_own_rules_dir_in_mount_is_never_merged_moved_or_deleted():
    """Point 1: a real rules/ with files — with or without a same-name
    conflict — survives doctor (read-only and fix), the launch pre-flight,
    scaffold and `cus doctor --fix-dirs` byte for byte, nothing of it reaches
    ~/.claude/rules, and the finding is not-healed and says what to do."""
    for conflict in (False, True):
        env = _Env()
        try:
            mount = env.bare_mount()
            _own_rules(mount, conflict)
            mount_before = _tree(mount / "rules")
            shared_before = _tree(env.claude_dir / "rules")
            assert "mine.md" not in shared_before

            def unchanged(step: str) -> None:
                assert not (mount / "rules").is_symlink(), f"{step}: still the person's real dir"
                assert _tree(mount / "rules") == mount_before, f"{step}: no file moved, deleted or changed"
                assert _tree(env.claude_dir / "rules") == shared_before, \
                    f"{step}: no mount rule made to apply to every session"

            for fix in (False, True, True):
                f = _finding(cus.doctor_mount(mount, fix=fix), "rules")
                unchanged(f"doctor_mount(fix={fix}, conflict={conflict})")
                assert f["healed"] is False, "never reported as healed"
                assert f["problem"] == "real dir where symlink expected"
                assert "left in place" in f["action"]
                # tells them what to do
                assert str(env.claude_dir / "rules") in f["action"] and "by hand" in f["action"]

            out = _launch_heal_output("slot-1", mount)
            unchanged("launch pre-flight")
            assert "could NOT heal slot-1/rules" in out and "doctor healed slot-1/rules" not in out

            cus.scaffold_mount_dir(mount)
            unchanged("scaffold_mount_dir")

            res = CliRunner().invoke(cus.doctor_cmd, ["--fix-dirs"])
            unchanged("cus doctor --fix-dirs")
            assert res.exit_code == 1 and "could NOT be healed" in res.output, res.output
        finally:
            env.restore()


def test_285_empty_rules_dir_is_still_replaced_by_the_link():
    """Point 1, the allowed heal: an EMPTY real rules/ holds nothing of
    anyone's, so it still becomes the link (read-only doctor changes nothing)."""
    env = _Env()
    try:
        mount = env.bare_mount()
        (mount / "rules").mkdir()
        f = _finding(cus.doctor_mount(mount, fix=False), "rules")
        assert f["healed"] is False and (mount / "rules").is_dir() and not (mount / "rules").is_symlink()
        f = _finding(cus.doctor_mount(mount, fix=True), "rules")
        assert f["healed"] is True
        assert (mount / "rules").is_symlink()
        assert (mount / "rules").resolve() == (env.claude_dir / "rules").resolve()
        assert [x for x in cus.doctor_mount(mount, fix=True) if x["entry"] == "rules"] == []
    finally:
        env.restore()


def test_285_other_shared_dirs_still_merge():
    """Point 1, other half: the real-dir merge of every OTHER shared dir is
    unchanged — a stray real skills/ is still folded into the shared one."""
    env = _Env()
    try:
        mount = env.bare_mount()
        (mount / "skills").unlink()
        (mount / "skills").mkdir()
        (mount / "skills" / "mine.md").write_text("a skill\n")
        f = _finding(cus.doctor_mount(mount, fix=True), "skills")
        assert f["healed"] is True and "moved 1 entries into shared, relinked" in f["action"]
        assert (mount / "skills").is_symlink()
        assert (env.claude_dir / "skills" / "mine.md").read_text() == "a skill\n"
    finally:
        env.restore()


# --- point 2 ---------------------------------------------------------------

def test_285_own_live_link_is_left_and_reported_not_repointed():
    """Point 2: CLAUDE.md / rules that are the person's own LIVE links to
    somewhere else are not repointed and not reported healed."""
    env = _Env()
    try:
        mount = env.bare_mount()
        own_md = env.root / "mine" / "CLAUDE.md"
        own_rules = env.root / "mine" / "rules"
        own_rules.mkdir(parents=True)
        own_md.write_text(OWN_MD)
        (own_rules / "mine.md").write_text(OWN_ONLY)
        (mount / "CLAUDE.md").symlink_to(own_md)
        (mount / "rules").symlink_to(own_rules)

        def unchanged(step: str) -> None:
            assert os.readlink(mount / "CLAUDE.md") == str(own_md), f"{step}: CLAUDE.md link not repointed"
            assert os.readlink(mount / "rules") == str(own_rules), f"{step}: rules link not repointed"
            assert (mount / "CLAUDE.md").read_text() == OWN_MD
            assert (mount / "rules" / "mine.md").read_text() == OWN_ONLY
            assert (env.claude_dir / "CLAUDE.md").read_text() == SHARED_MD
            assert not (env.claude_dir / "rules" / "mine.md").exists()

        for fix in (False, True, True):
            findings = cus.doctor_mount(mount, fix=fix)
            unchanged(f"doctor_mount(fix={fix})")
            for entry, own in (("CLAUDE.md", own_md), ("rules", own_rules)):
                f = _finding(findings, entry)
                assert f["healed"] is False, f"{entry}: never reported as healed"
                assert str(own) in f["problem"], "says where the link points"
                assert "left in place" in f["action"] and "by hand" in f["action"]

        out = _launch_heal_output("slot-1", mount)
        unchanged("launch pre-flight")
        assert "could NOT heal slot-1/CLAUDE.md" in out and "could NOT heal slot-1/rules" in out
        assert "doctor healed slot-1/CLAUDE.md" not in out and "doctor healed slot-1/rules" not in out
        cus.scaffold_mount_dir(mount)
        unchanged("scaffold_mount_dir")
        res = CliRunner().invoke(cus.doctor_cmd, ["--fix-dirs"])
        unchanged("cus doctor --fix-dirs")
        assert res.exit_code == 1, res.output

        # A link that reaches the shared entry by another spelling is not "elsewhere".
        (mount / "CLAUDE.md").unlink()
        (mount / "CLAUDE.md").symlink_to(os.path.relpath(env.claude_dir / "CLAUDE.md", mount))
        assert [x for x in cus.doctor_mount(mount, fix=True) if x["entry"] == "CLAUDE.md"] == []
    finally:
        env.restore()


def test_285_dangling_link_is_still_repointed_and_other_entries_as_before():
    """Point 2, other half: a dangling CLAUDE.md / rules link reads nothing,
    so it is still repointed; and a live wrong-target link for the OTHER
    shared entries (settings.json, skills) is repointed as before."""
    env = _Env()
    try:
        mount = env.bare_mount()
        (mount / "CLAUDE.md").symlink_to(env.root / "gone" / "CLAUDE.md")
        (mount / "rules").symlink_to(env.root / "gone" / "rules")
        elsewhere = env.root / "elsewhere"
        (elsewhere / "skills").mkdir(parents=True)
        (elsewhere / "settings.json").write_text("{}")
        for entry in ("settings.json", "skills"):
            (mount / entry).unlink()
            (mount / entry).symlink_to(elsewhere / entry)

        dry = cus.doctor_mount(mount, fix=False)
        assert {f["entry"] for f in dry} == {"CLAUDE.md", "rules", "settings.json", "skills"}
        assert os.readlink(mount / "CLAUDE.md") == str(env.root / "gone" / "CLAUDE.md"), "read-only changes nothing"

        findings = cus.doctor_mount(mount, fix=True)
        for entry in ("CLAUDE.md", "rules", "settings.json", "skills"):
            f = _finding(findings, entry)
            assert f["healed"] is True and "repointed" in f["action"], f
            assert (mount / entry).is_symlink()
            assert (mount / entry).resolve() == (env.claude_dir / entry).resolve(), entry
        assert cus.doctor_mount(mount, fix=True) == []
    finally:
        env.restore()


# --- point 3 ---------------------------------------------------------------

def _is_shared_md(env: _Env, d: Path) -> None:
    link = d / "CLAUDE.md"
    assert link.is_symlink(), f"{d.name}: CLAUDE.md is linked at creation"
    assert link.resolve() == (env.claude_dir / "CLAUDE.md").resolve()
    assert link.read_text() == SHARED_MD
    assert (d / "rules").is_symlink(), f"{d.name}: rules linked beside it"


def _creation_paths(env: _Env) -> dict[str, Path]:
    """Run every way cus creates a mount or login directory; return name → dir.
    No doctor run anywhere in here."""
    made: dict[str, Path] = {}

    # 1. slot / lane mounts
    made["scaffold_mount_dir"] = env.accounts_dir / "slot-1"
    cus.scaffold_mount_dir(made["scaffold_mount_dir"])

    # 2. pooled login family (`cus login-mount <account>` starts Claude here)
    made["scaffold_login_family_dir"] = cus.scaffold_login_family_dir("alpha", "family-1")

    # 3. per-(account, slot) login store (`cus login-mount <slot> <account>`)
    made["scaffold_login_store_dir"] = cus.scaffold_login_store_dir("alpha", "slot-9")

    # 4. `cus add <name>`
    res = CliRunner().invoke(cus.add_cmd, ["beta"])
    assert res.exit_code == 0, res.output
    made["cus add"] = env.accounts_dir / "account-beta"

    # 5. `cus init` importing a legacy sibling config dir (fake credentials)
    legacy = env.root / ".claude-legacy"
    legacy.mkdir()
    (legacy / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": "fake"}}))
    (legacy / ".claude.json").write_text("{}")
    # 6. …and the same `cus init` migrating an old-layout managed account dir
    old = env.accounts_dir / "account-gamma"
    old.mkdir()
    (old / "credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": "fake"}}))
    res = CliRunner().invoke(cus.init, [])
    assert res.exit_code == 0, res.output
    made["cus init (import)"] = env.accounts_dir / "account-legacy"
    made["cus init (migrate_account_dir)"] = old

    # 7. migrate_account_dir's already-migrated branch (runs on every swap)
    done = env.accounts_dir / "account-delta"
    done.mkdir()
    (done / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": "fake"}}))
    (done / ".claude.json").write_text("{}")
    assert cus.migrate_account_dir(done)["action"] == "patched_symlinks"
    made["migrate_account_dir (already migrated)"] = done
    return made


def test_285_every_creation_path_links_claude_md():
    """Point 3: every way a mount or login directory is created links
    CLAUDE.md (and rules) when the user has one — before any doctor run."""
    env = _Env()
    try:
        made = _creation_paths(env)
        assert len(made) == 7
        for name, d in made.items():
            assert d.is_dir(), name
            _is_shared_md(env, d)
        # …and doctor then has nothing to say about either entry on any of them.
        for name, d in made.items():
            left = [f for f in cus.doctor_mount(d, fix=False) if f["entry"] in ("CLAUDE.md", "rules")]
            assert left == [], f"{name}: {left}"
    finally:
        env.restore()


def test_285_creation_paths_invent_nothing_and_respect_what_is_there():
    """Point 3, the guards: with no ~/.claude/CLAUDE.md no path creates one
    (no dangling link); and a re-run of a creation path over a dir that
    already holds a person's own CLAUDE.md — real file or own link, live or
    dangling — leaves it exactly as it is."""
    env = _Env(with_memory=False)
    try:
        for name, d in _creation_paths(env).items():
            assert not os.path.lexists(d / "CLAUDE.md"), f"{name}: no CLAUDE.md invented"
        assert not os.path.lexists(env.claude_dir / "CLAUDE.md")
    finally:
        env.restore()

    env = _Env()
    try:
        own_target = env.root / "mine.md"
        own_target.write_text(OWN_MD)
        real = cus.login_family_dir("alpha", "family-1")
        linked = cus.login_family_dir("alpha", "family-2")
        dangling = cus.login_family_dir("alpha", "family-3")
        for d in (real, linked, dangling):
            d.mkdir(parents=True)
        (real / "CLAUDE.md").write_text(OWN_MD)
        (linked / "CLAUDE.md").symlink_to(own_target)
        (dangling / "CLAUDE.md").symlink_to(env.root / "gone.md")
        for fam in ("family-1", "family-2", "family-3"):
            cus.scaffold_login_family_dir("alpha", fam)
        assert not (real / "CLAUDE.md").is_symlink() and (real / "CLAUDE.md").read_text() == OWN_MD
        assert os.readlink(linked / "CLAUDE.md") == str(own_target)
        assert os.readlink(dangling / "CLAUDE.md") == str(env.root / "gone.md")
    finally:
        env.restore()


# --- point 4 ---------------------------------------------------------------

def test_285_wrong_shaped_entry_is_reported_and_untouched():
    """Point 4: a directory named CLAUDE.md, or a file named rules, gets a
    not-healed finding (it was silence) and nothing is touched."""
    env = _Env()
    try:
        mount = env.bare_mount()
        (mount / "CLAUDE.md").mkdir()
        (mount / "CLAUDE.md" / "notes.md").write_text("inside\n")
        (mount / "rules").write_text("a file, not a dir\n")
        other = env.bare_mount("slot-2")
        (other / "CLAUDE.md").mkdir()  # even an EMPTY directory is not ours to remove

        def unchanged(step: str) -> None:
            assert (mount / "CLAUDE.md").is_dir() and not (mount / "CLAUDE.md").is_symlink(), step
            assert (mount / "CLAUDE.md" / "notes.md").read_text() == "inside\n", step
            assert (mount / "rules").is_file() and not (mount / "rules").is_symlink(), step
            assert (mount / "rules").read_text() == "a file, not a dir\n", step
            assert (other / "CLAUDE.md").is_dir() and not (other / "CLAUDE.md").is_symlink(), step
            assert (env.claude_dir / "CLAUDE.md").read_text() == SHARED_MD, step
            assert sorted(p.name for p in (env.claude_dir / "rules").iterdir()) == ["style.md"], step

        for fix in (False, True, True):
            findings = cus.doctor_mount(mount, fix=fix)
            unchanged(f"doctor_mount(fix={fix})")
            for entry, want in (("CLAUDE.md", "not a file"), ("rules", "not a directory")):
                f = _finding(findings, entry)
                assert f["healed"] is False
                assert want in f["problem"], f
                assert "nothing touched" in f["action"] and "by hand" in f["action"]
            f = _finding(cus.doctor_mount(other, fix=fix), "CLAUDE.md")
            assert f["healed"] is False

        out = _launch_heal_output("slot-1", mount)
        cus.scaffold_mount_dir(mount)
        unchanged("launch pre-flight + scaffold")
        assert "could NOT heal slot-1/CLAUDE.md" in out and "could NOT heal slot-1/rules" in out
        res = CliRunner().invoke(cus.doctor_cmd, [])
        assert res.exit_code == 1 and "not a file" in res.output and "not a directory" in res.output, res.output
        res = CliRunner().invoke(cus.doctor_cmd, ["--fix-dirs"])
        unchanged("cus doctor --fix-dirs")
        assert res.exit_code == 1, res.output
    finally:
        env.restore()


def test_285_wrong_shape_of_other_entries_is_still_not_doctors_business():
    """Point 4, scope: the new finding is for CLAUDE.md and rules only — a
    directory named settings.json or a file named skills is passed over as
    before."""
    env = _Env()
    try:
        mount = env.bare_mount()
        for entry in ("settings.json", "skills"):
            (mount / entry).unlink()
        (mount / "settings.json").mkdir()
        (mount / "skills").write_text("x")
        for fix in (False, True):
            found = [f for f in cus.doctor_mount(mount, fix=fix) if f["entry"] in ("settings.json", "skills")]
            assert found == []
        assert (mount / "settings.json").is_dir() and (mount / "skills").read_text() == "x"
    finally:
        env.restore()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok {name}")
