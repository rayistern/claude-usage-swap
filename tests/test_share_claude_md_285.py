"""GH #285: lane/account mounts share the user's CLAUDE.md and rules/.

From Claude Code 2.1.351 the user memory file is read from
`$CLAUDE_CONFIG_DIR/CLAUDE.md` (and rules from `$CLAUDE_CONFIG_DIR/rules`),
not from `~/.claude/`. cus mounts linked settings.json, skills/ and the rest
back to `~/.claude` but not these two, so a mounted session whose cwd is
outside $HOME started with no global instructions at all.

Locks in:
  1. a new mount gets `CLAUDE.md` (like settings.json) and `rules` (like
     skills/); an existing mount is healed by the launch pre-flight and by
     `cus doctor --fix-dirs`;
  2. when `~/.claude/CLAUDE.md` / `~/.claude/rules` do not exist nothing is
     created or reported, and the links appear on the next heal once they do;
  3. a real non-JSON file where a link is expected (a person's own CLAUDE.md
     in a mount) is never replaced, folded or deleted — it is reported with
     healed=False. The JSON stub-fold for the settings files is unchanged.

Throwaway trees live under $HOME, not /tmp (the issue's testing gotcha: a
config dir under /tmp loads no user memory in Claude Code, so anyone who
points a real probe at one of these trees gets a false negative there).
Override the parent with CUS_TEST_HOME_TMP.

Run standalone:  python3 tests/test_share_claude_md_285.py
Run under pytest: pytest tests/test_share_claude_md_285.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from click.testing import CliRunner

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cus  # noqa: E402

SHARED_MD = "# global instructions\nalways be kind\n"
OWN_MD = "@~/.claude/CLAUDE.md\nmy own per-mount notes\n"


def _tmp_parent() -> Path:
    override = os.environ.get("CUS_TEST_HOME_TMP")
    parent = Path(override) if override else Path.home() / ".cache" / "cus-tests"
    parent.mkdir(parents=True, exist_ok=True)
    return parent


class _Env:
    """Throwaway production-shaped tree (same constant-patching pattern as
    test_slots_doctor_sync._Env). `with_memory=False` models a box whose
    `~/.claude` has neither CLAUDE.md nor rules/."""

    def __init__(self, with_memory: bool = True) -> None:
        self._parent = _tmp_parent()
        root = Path(tempfile.mkdtemp(prefix="cus285-", dir=self._parent))
        self.root = root
        self.claude_dir = root / ".claude"
        self.accounts_dir = root / "claude-accounts"
        for sub in ("projects", "skills"):
            (self.claude_dir / sub).mkdir(parents=True)
        (self.claude_dir / "settings.json").write_text(json.dumps({"hooks": {"Stop": []}}))
        self.accounts_dir.mkdir()
        if with_memory:
            self.add_memory()
        cus.write_json(self.accounts_dir / "state.json", {"active": None, "accounts": {}, "swap_history": []})

        self._saved = {k: getattr(cus, k) for k in
                       ("HOME", "CLAUDE_DIR", "CLAUDE_JSON", "CREDS_JSON", "ACCOUNTS_DIR", "STATE_JSON", "CONFIG_YAML")}
        cus.HOME = root
        cus.CLAUDE_DIR = self.claude_dir
        cus.CLAUDE_JSON = root / ".claude.json"
        cus.CREDS_JSON = self.claude_dir / ".credentials.json"
        cus.ACCOUNTS_DIR = self.accounts_dir
        cus.STATE_JSON = self.accounts_dir / "state.json"
        cus.CONFIG_YAML = self.accounts_dir / "config.yaml"
        self._saved_mount_pids = cus.mount_pids
        cus.mount_pids = lambda mount: []

    def add_memory(self) -> None:
        (self.claude_dir / "CLAUDE.md").write_text(SHARED_MD)
        (self.claude_dir / "rules").mkdir()
        (self.claude_dir / "rules" / "style.md").write_text("rule one\n")

    def bare_mount(self, name: str = "slot-1") -> Path:
        """A mount as it stood before the fix: scaffolded, no CLAUDE.md, no rules."""
        mount = self.accounts_dir / name
        cus.scaffold_mount_dir(mount)
        for entry in ("CLAUDE.md", "rules"):
            if (mount / entry).is_symlink():
                (mount / entry).unlink()
        return mount

    def restore(self) -> None:
        for k, v in self._saved.items():
            setattr(cus, k, v)
        cus.mount_pids = self._saved_mount_pids
        shutil.rmtree(self.root, ignore_errors=True)
        try:
            self._parent.rmdir()  # only when no other run is using it
        except OSError:
            pass


def _shared(env: _Env, mount: Path) -> None:
    for entry in ("CLAUDE.md", "rules"):
        link = mount / entry
        assert link.is_symlink(), f"{entry} is a symlink in the mount"
        assert link.resolve() == (env.claude_dir / entry).resolve(), f"{entry} points at ~/.claude/{entry}"
    assert (mount / "CLAUDE.md").read_text() == SHARED_MD
    assert (mount / "rules" / "style.md").read_text() == "rule one\n"


def test_285_new_mount_shares_claude_md_and_rules():
    """Point 1, creation: same treatment as settings.json and skills/."""
    env = _Env()
    try:
        assert not str(env.root.resolve()).startswith(tempfile.gettempdir() + os.sep), \
            "probe trees go under $HOME, never /tmp (issue 285 gotcha)"
        mount = env.accounts_dir / "slot-1"
        cus.scaffold_mount_dir(mount)
        assert (mount / "settings.json").is_symlink() and (mount / "skills").is_symlink()
        _shared(env, mount)
        # One file, not a copy: an edit to the shared file is what the mount reads.
        (env.claude_dir / "CLAUDE.md").write_text(SHARED_MD + "edited\n")
        assert (mount / "CLAUDE.md").read_text().endswith("edited\n")
        assert cus.scaffold_mount_dir(mount) == [], "re-scaffold is a no-op"
        assert cus.doctor_mount(mount, fix=False) == [], "a new mount is canonical"
    finally:
        env.restore()


def test_285_launch_preflight_heals_existing_mount():
    """Point 1, existing mounts: the launch pre-flight (doctor_mount fix=True
    via _launch_heal_mount) links both and says it healed them."""
    env = _Env()
    try:
        mount = env.bare_mount()
        entries = {f["entry"]: f for f in cus.doctor_mount(mount, fix=False)}
        assert entries["CLAUDE.md"]["problem"] == "missing symlink"
        assert entries["rules"]["problem"] == "missing symlink"
        assert not (mount / "CLAUDE.md").exists(), "a read-only doctor run changes nothing"

        runner_out = []
        orig_echo = cus.click.echo
        cus.click.echo = lambda msg=None, **kw: runner_out.append(str(msg))
        try:
            cus._launch_heal_mount("slot-1", mount)
        finally:
            cus.click.echo = orig_echo
        _shared(env, mount)
        out = "\n".join(runner_out)
        assert "doctor healed slot-1/CLAUDE.md" in out and "doctor healed slot-1/rules" in out
        assert "could NOT heal" not in out
        assert cus.doctor_mount(mount, fix=True) == [], "healed mount re-runs clean"
    finally:
        env.restore()


def test_285_doctor_fix_dirs_heals_every_mount():
    """Point 1, existing mounts: `cus doctor --fix-dirs` heals slots and
    account dirs in one pass and exits 0."""
    env = _Env()
    try:
        slot = env.bare_mount("slot-1")
        acct = env.bare_mount("account-alpha")
        res = CliRunner().invoke(cus.doctor_cmd, [])
        assert res.exit_code == 1, "plain doctor reports the drift (read-only)"
        assert not (slot / "CLAUDE.md").exists()
        res = CliRunner().invoke(cus.doctor_cmd, ["--fix-dirs"])
        assert res.exit_code == 0, res.output
        _shared(env, slot)
        _shared(env, acct)
        res = CliRunner().invoke(cus.doctor_cmd, [])
        assert res.exit_code == 0 and "all mounts canonical" in res.output, res.output
    finally:
        env.restore()


def test_285_absent_shared_memory_invents_nothing_then_links_when_it_appears():
    """Point 2: no ~/.claude/CLAUDE.md and no ~/.claude/rules → the mount holds
    neither entry (no dangling link, no empty file or dir), nothing is created
    in ~/.claude, doctor has nothing to say. When they appear later the next
    heal links them."""
    env = _Env(with_memory=False)
    try:
        mount = env.accounts_dir / "slot-1"
        cus.scaffold_mount_dir(mount)
        for entry in ("CLAUDE.md", "rules"):
            assert not os.path.lexists(mount / entry), f"no {entry} of any kind in the mount"
            assert not os.path.lexists(env.claude_dir / entry), f"~/.claude/{entry} was not invented"
        assert cus.doctor_mount(mount, fix=False) == []
        assert cus.doctor_mount(mount, fix=True) == []
        for entry in ("CLAUDE.md", "rules"):
            assert not os.path.lexists(mount / entry)
            assert not os.path.lexists(env.claude_dir / entry)

        # A person's own CLAUDE.md in the mount is not doctor's business either.
        own = env.accounts_dir / "slot-2"
        cus.scaffold_mount_dir(own)
        (own / "CLAUDE.md").write_text(OWN_MD)
        assert cus.doctor_mount(own, fix=True) == []
        assert (own / "CLAUDE.md").read_text() == OWN_MD and not (own / "CLAUDE.md").is_symlink()

        # The user writes the files later: nothing changes until a heal runs…
        env.add_memory()
        assert not os.path.lexists(mount / "CLAUDE.md")
        # …and the next launch pre-flight / doctor --fix-dirs links them.
        healed = {f["entry"]: f for f in cus.doctor_mount(mount, fix=True)}
        assert healed["CLAUDE.md"]["healed"] is True and healed["rules"]["healed"] is True
        _shared(env, mount)
        # New mounts created from then on are born with them.
        fresh = env.accounts_dir / "slot-3"
        cus.scaffold_mount_dir(fresh)
        _shared(env, fresh)
    finally:
        env.restore()


def test_285_real_claude_md_in_mount_is_left_in_place_and_reported():
    """Point 3: a real non-JSON file where the link is expected is never
    replaced, folded or deleted; the finding says not healed."""
    env = _Env()
    try:
        mount = env.bare_mount()
        (mount / "CLAUDE.md").write_text(OWN_MD)
        before = sorted(p.name for p in mount.iterdir())

        for fix in (False, True, True):
            findings = cus.doctor_mount(mount, fix=fix)
            f = next(x for x in findings if x["entry"] == "CLAUDE.md")
            assert f["problem"] == "real file where symlink expected"
            assert f["healed"] is False, "never reported as healed"
            assert "left in place" in f["action"]
            assert not (mount / "CLAUDE.md").is_symlink(), "not replaced by a link"
            assert (mount / "CLAUDE.md").read_text() == OWN_MD, "content untouched"
            assert (env.claude_dir / "CLAUDE.md").read_text() == SHARED_MD, "nothing folded into the shared file"
            assert not list(mount.glob("CLAUDE.md.stub-bak.*")), "not moved aside"
        # rules/ was missing and is still healed beside it; nothing else appeared.
        assert (mount / "rules").is_symlink()
        assert sorted(p.name for p in mount.iterdir()) == sorted(before + ["rules"])

        # Launch says so in red rather than claiming a heal; doctor exits 1.
        res = CliRunner().invoke(cus.doctor_cmd, ["--fix-dirs"])
        assert res.exit_code == 1 and "could NOT be healed" in res.output, res.output
        assert (mount / "CLAUDE.md").read_text() == OWN_MD
        # scaffold (run at every launch) leaves it too.
        cus.scaffold_mount_dir(mount)
        assert (mount / "CLAUDE.md").read_text() == OWN_MD and not (mount / "CLAUDE.md").is_symlink()
    finally:
        env.restore()


def test_285_real_claude_md_that_parses_as_json_is_still_left():
    """Point 3, the sharp case: the decision is by file name, not content. A
    CLAUDE.md whose text happens to be valid JSON must not go through the
    settings stub-fold (which would write its keys into the shared CLAUDE.md
    as JSON and move the person's file aside)."""
    env = _Env()
    try:
        mount = env.bare_mount()
        text = '{"note": "this is my memory file"}'
        (mount / "CLAUDE.md").write_text(text)
        (env.claude_dir / "CLAUDE.md").write_text('{"shared": true}')
        f = next(x for x in cus.doctor_mount(mount, fix=True) if x["entry"] == "CLAUDE.md")
        assert f["healed"] is False
        assert (mount / "CLAUDE.md").read_text() == text and not (mount / "CLAUDE.md").is_symlink()
        assert (env.claude_dir / "CLAUDE.md").read_text() == '{"shared": true}'
        assert not list(mount.glob("CLAUDE.md.stub-bak.*"))
    finally:
        env.restore()


def test_285_settings_json_stub_fold_unchanged():
    """Point 3, other half: the JSON stub-fold for the settings files behaves
    as before — novel keys folded, shared wins conflicts, stub kept, relinked —
    and an unparseable settings.json is still left and reported."""
    env = _Env()
    try:
        mount = env.bare_mount()
        (mount / "settings.json").unlink()
        (mount / "settings.json").write_text(json.dumps({"theme": "dark", "hooks": {"Stop": ["x"]}}))
        f = next(x for x in cus.doctor_mount(mount, fix=True) if x["entry"] == "settings.json")
        assert f["healed"] is True and "relinked" in f["action"]
        assert (mount / "settings.json").is_symlink()
        shared = json.loads((env.claude_dir / "settings.json").read_text())
        assert shared == {"hooks": {"Stop": []}, "theme": "dark"}, "novel key folded, shared value kept"
        assert len(list(mount.glob("settings.json.stub-bak.*"))) == 1, "stub preserved"

        other = env.bare_mount("slot-2")
        (other / "settings.json").unlink()
        (other / "settings.json").write_text("not json {")
        f = next(x for x in cus.doctor_mount(other, fix=True) if x["entry"] == "settings.json")
        assert f["healed"] is False and "unparseable" in f["problem"]
        assert (other / "settings.json").read_text() == "not json {"
    finally:
        env.restore()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok {name}")
