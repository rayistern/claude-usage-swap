"""GH #238 — the 2026-09-18 incidents (slot-3 walled four accounts in a row):

  A. `cus deprioritize` / `cus reprioritize`: a pane or lane that can WAIT for
     its window to reset. The daemon never moves it off a wall (ladder or
     reactive-429), never counts it as needing a target, and its SOS is
     downgraded to INFO the way `cus disable` does for an account. A
     deprioritized pane sharing a lane with normal panes is a MIXED-PRIORITY
     conflict: surfaced everywhere, resolved nowhere (neither behaviour).
  C. One lane per account per daemon cycle: slot-10/12/13 all landed on rayi6
     the moment its families appeared. Now the 2nd/3rd HOLD until the next
     cycle has re-polled what the first move cost.
  D. `cus launch --lane`: (1) recognise a lane that already holds its OWN
     claimed family for the account (`cus slot move` leases one) instead of
     refusing with #104; (2) `--dry-run` runs every refusal check and writes
     nothing, so the split can pre-flight BEFORE killing the pane's old claude
     (three panes stranded at a bare shell on 2026-09-18/19).

Run standalone:  python3 tests/test_deprioritize_one_lane_launch_lane_238.py
Run under pytest: pytest tests/test_deprioritize_one_lane_launch_lane_238.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import json
import os

import click
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cus  # noqa: E402
from click.testing import CliRunner  # noqa: E402
from test_login_pool import _Env, _usage, _reactive, _reactive_cfg  # noqa: E402
from test_lane_clustering_spread import _cfg  # noqa: E402


def _stub_panes(panes):
    """Replace the live tmux scan with a fixed [(name, %id, slot)] list."""
    orig = cus._live_pane_slots
    cus._live_pane_slots = lambda tmux_socket=None: list(panes)
    cus._deprio_view_cache_clear()
    return orig


def _restore_panes(orig):
    cus._live_pane_slots = orig
    cus._deprio_view_cache_clear()


# --------------------------------------------------------------------------
# A. the view: effective slots and the mixed-priority conflict (pure)
# --------------------------------------------------------------------------

def test_view_is_empty_and_makes_no_tmux_call_when_nothing_is_configured():
    orig = _stub_panes([("boom", "%1", "slot-1")])
    try:
        cus._live_pane_slots = lambda tmux_socket=None: (_ for _ in ()).throw(AssertionError("tmux scanned"))
        v = cus.deprioritized_view({})
        assert v["slots"] == set() and v["conflicts"] == {} and v["panes"] == {}
    finally:
        _restore_panes(orig)


def test_view_pane_alone_on_its_lane_deprioritizes_the_lane_but_a_shared_lane_is_a_conflict():
    cfg = {"session_locks": {"deprioritized_panes": ["2good1a"]}}
    live = [("2good1a", "%20", "slot-3"), ("4mainsite1a", "%10", "slot-3"),
            ("8jira2a", "%6", "slot-3"), ("cus1a", "%2", "slot-9")]
    v = cus.deprioritized_view(cfg, live_panes=live)
    assert "slot-3" not in v["slots"]                       # NOT silently deprioritized
    assert "slot-3" in v["conflicts"]
    msg = v["conflicts"]["slot-3"]
    assert "2good1a is deprioritized" in msg and "2 normal pane(s)" in msg and "split it out" in msg
    assert v["panes"][(None, "%20")] == ("2good1a", True, "slot-3")
    # alone on its lane => the lane is effectively deprioritized, no conflict
    v2 = cus.deprioritized_view(cfg, live_panes=[("2good1a", "%20", "slot-3"), ("cus1a", "%2", "slot-9")])
    assert v2["slots"] == {"slot-3"} and v2["conflicts"] == {}
    # a %pane id works as the name; an explicit slot is a whole-lane choice, never a conflict
    v3 = cus.deprioritized_view({"session_locks": {"deprioritized_panes": ["%20"]}}, live_panes=live)
    assert "slot-3" in v3["conflicts"]
    v4 = cus.deprioritized_view({"session_locks": {"deprioritized_slots": ["slot-3"]}}, live_panes=live)
    assert v4["slots"] == {"slot-3"} and v4["conflicts"] == {}


# --------------------------------------------------------------------------
# A. commands persist the flag; unknown-init refuses
# --------------------------------------------------------------------------

def test_deprioritize_and_reprioritize_persist_slot_and_pane_flags():
    env = _Env(accounts=("alpha", "beta"))
    env.set_config({})
    orig = _stub_panes([("2good1a", "%20", "slot-3"), ("other", "%21", "slot-3")])
    try:
        r = CliRunner().invoke(cus.cli, ["deprioritize", "3"])
        assert r.exit_code == 0, r.output
        assert cus.read_yaml(cus.CONFIG_YAML)["session_locks"]["deprioritized_slots"] == ["slot-3"]
        r = CliRunner().invoke(cus.cli, ["deprioritize", "slot-3"])
        assert "already deprioritized" in r.output
        r = CliRunner().invoke(cus.cli, ["reprioritize", "slot-3"])
        assert r.exit_code == 0 and "Reprioritized slot-3" in r.output, r.output
        assert cus.read_yaml(cus.CONFIG_YAML)["session_locks"]["deprioritized_slots"] == []
        # a pane: persisted by name, its live lane named, and the conflict said NOW
        r = CliRunner().invoke(cus.cli, ["deprioritize", "2good1a"])
        assert r.exit_code == 0, r.output
        assert cus.read_yaml(cus.CONFIG_YAML)["session_locks"]["deprioritized_panes"] == ["2good1a"]
        assert "currently runs in slot-3" in r.output and "MIXED PRIORITY" in r.output
        r = CliRunner().invoke(cus.cli, ["reprioritize", "2good1a"])
        assert cus.read_yaml(cus.CONFIG_YAML)["session_locks"]["deprioritized_panes"] == []
        r = CliRunner().invoke(cus.cli, ["reprioritize", "2good1a"])
        assert "was not deprioritized" in r.output
    finally:
        _restore_panes(orig)
        env.restore()


# --------------------------------------------------------------------------
# A. the daemon never moves a deprioritized lane, and picks NEITHER behaviour
#    for a mixed lane
# --------------------------------------------------------------------------

def _hot_alpha_clean_beta(env):
    state = cus.load_state()
    state["accounts"]["alpha"].update({"current_5h_pct": 96.0, "current_7d_pct": 20.0, "next_swap_at_pct": 95})
    state["accounts"]["beta"].update({"current_5h_pct": 5.0, "current_7d_pct": 10.0})
    cus.save_state(state)
    return cus.load_state(), {"alpha": _usage(96.0, 20.0), "beta": _usage(5.0, 10.0)}


def test_ladder_never_moves_a_deprioritized_lane_off_its_wall():
    """2good1a's lane at 96% with a clean beta available: a normal lane moves;
    the deprioritized one stays and the log says why."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({})
        s1 = env.make_slot("alpha", live=True)
        state, usage = _hot_alpha_clean_beta(env)
        control = cus.decide_slot_swaps(state, _cfg(), usage, exclude_accounts={"alpha"})
        assert [m["slot"] for m in control] == [s1], control
        cfg = cus.deep_merge(_cfg(), {"session_locks": {"deprioritized_slots": [s1]}})
        assert cus.decide_slot_swaps(state, cfg, usage, exclude_accounts={"alpha"}) == []
        # by PANE name, alone on its lane => same thing
        orig = _stub_panes([("2good1a", "%20", s1)])
        try:
            cfg = cus.deep_merge(_cfg(), {"session_locks": {"deprioritized_panes": ["2good1a"]}})
            assert cus.decide_slot_swaps(state, cfg, usage, exclude_accounts={"alpha"}) == []
            # MIXED: 2good1a shares s1 with a normal pane => NEITHER: no move
            cus._live_pane_slots = lambda tmux_socket=None: [("2good1a", "%20", s1), ("4mainsite1a", "%10", s1)]
            assert cus.decide_slot_swaps(state, cfg, usage, exclude_accounts={"alpha"}) == []
        finally:
            _restore_panes(orig)
    finally:
        env.restore()


def test_reactive_429_never_moves_a_deprioritized_lane():
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({})
        s1 = env.make_slot("alpha", live=True)
        state = cus.load_state()
        state["accounts"]["alpha"].update({"current_5h_pct": 95.0, "current_7d_pct": 30.0})
        state["accounts"]["beta"].update({"current_5h_pct": 5.0, "current_7d_pct": 10.0})
        cus.save_state(state)
        state = cus.load_state()
        assert len(_reactive(env, state, _reactive_cfg(False), {"sA": s1}, set())) == 1   # control
        cfg = cus.deep_merge(_reactive_cfg(False), {"session_locks": {"deprioritized_slots": [s1]}})
        assert _reactive(env, state, cfg, {"sA": s1}, set()) == []
    finally:
        env.restore()


# --------------------------------------------------------------------------
# A. SOS: URGENT for a deprioritized lane becomes INFO; a mixed lane WARNs
# --------------------------------------------------------------------------

def test_sos_downgrades_a_deprioritized_lane_to_info_and_warns_on_a_mixed_lane():
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({})
        s1 = env.make_slot("alpha", live=True)
        state = cus.load_state()
        state["accounts"]["alpha"].update({"current_5h_pct": 100.0, "current_7d_pct": 30.0, "next_swap_at_pct": 95})
        state["accounts"]["beta"].update({"current_5h_pct": 100.0, "current_7d_pct": 100.0, "next_swap_at_pct": 95})
        cus.save_state(state)
        state = cus.load_state()
        base = cus.deep_merge(cus.DEFAULT_CONFIG, {"mode": "per_session"})
        loud = [c for c in cus.diagnose(state, base)
                if s1 in c.summary and c.severity in ("urgent", "warning")]
        assert loud, "control: the walled lane with no target must be loud before deprioritizing"
        cfg = cus.deep_merge(base, {"session_locks": {"deprioritized_slots": [s1]}})
        after = cus.diagnose(state, cfg)
        assert not [c for c in after if s1 in c.summary and c.severity in ("urgent", "warning")], after
        info = [c for c in after if s1 in c.summary and c.severity == "info"]
        assert info and "deprioritized lane" in info[0].summary and "reprioritize" in info[0].action
        # mixed lane: a WARNING of its own that names the split
        orig = _stub_panes([("2good1a", "%20", s1), ("4mainsite1a", "%10", s1)])
        try:
            cfg = cus.deep_merge(base, {"session_locks": {"deprioritized_panes": ["2good1a"]}})
            mixed = [c for c in cus.diagnose(state, cfg) if "MIXED PRIORITY" in c.summary]
            assert mixed and mixed[0].severity == "warning" and "split it out" in mixed[0].action
            assert "NEITHER" in mixed[0].action
        finally:
            _restore_panes(orig)
    finally:
        env.restore()


# --------------------------------------------------------------------------
# A. the flag shows in `cus panes` (rows, table, --me) and `cus sessions` rows
# --------------------------------------------------------------------------

def test_panes_rows_carry_the_flag_and_the_conflict():
    rows = [{"pane": "%20", "tmux_session": "2good1a", "slot": "slot-3"},
            {"pane": "%10", "tmux_session": "4mainsite1a", "slot": "slot-3"},
            {"pane": "%2", "tmux_session": "cus1a", "slot": "slot-9"}]
    cus.apply_deprioritization_to_pane_rows(rows, {})
    assert all(r["deprioritized"] is False and r["deprioritized_conflict"] is None for r in rows)
    cus.apply_deprioritization_to_pane_rows(rows, {"session_locks": {"deprioritized_panes": ["2good1a"]}})
    assert rows[0]["deprioritized"] is True and rows[1]["deprioritized"] is False
    assert "split it out" in rows[0]["deprioritized_conflict"] and rows[1]["deprioritized_conflict"] == rows[0]["deprioritized_conflict"]
    assert rows[2]["deprioritized_conflict"] is None
    cus.apply_deprioritization_to_pane_rows(rows, {"session_locks": {"deprioritized_slots": ["slot-9"]}})
    assert rows[2]["deprioritized"] is True and rows[2]["deprioritized_conflict"] is None


def test_panes_table_and_me_print_the_flag(monkeypatch, tmp_path):
    from test_panes_view import _pane_on, _pm_state, FABLE_HEAVY, _payload  # noqa: E402
    row, head = _pane_on(monkeypatch, tmp_path, "s-dep", FABLE_HEAVY, _pm_state(10.0))
    row["deprioritized"], row["deprioritized_conflict"] = True, None
    table = cus.render_panes_table(_payload([row], {"rayi5": head}))
    assert "└─ deprioritized: wall-and-wait" in table
    me = cus.render_me(_payload([row], {"rayi5": head}), row)
    assert "DEPRIORITIZED (wall-and-wait" in me
    row["deprioritized_conflict"] = "slot-7: x is deprioritized but shares the lane with 1 normal pane(s) (y); split it out"
    assert "MIXED PRIORITY: slot-7" in cus.render_panes_table(_payload([row], {"rayi5": head}))
    assert "MIXED PRIORITY: slot-7" in cus.render_me(_payload([row], {"rayi5": head}), row)


# --------------------------------------------------------------------------
# C. one lane per account per cycle (ladder and reactive)
# --------------------------------------------------------------------------

def test_two_walled_lanes_one_target_only_one_lands_per_cycle():
    """The rayi6 pile-up: two hot lanes, one clean account with TWO free
    families. Pre-fix both landed in one cycle; now one lands, one holds."""
    env = _Env(accounts=("alpha", "beta", "gamma"))
    try:
        env.set_config({})
        s1 = env.make_slot("alpha", live=True)
        s2 = env.make_slot("alpha", live=True)
        env.make_slot("beta", live=True)
        env.make_slot("gamma", live=True)
        env.plant_family("beta", "family-1", "rt-b1")
        env.plant_family("beta", "family-2", "rt-b2")
        state = cus.load_state()
        state["accounts"]["alpha"].update({"current_5h_pct": 96.0, "current_7d_pct": 30.0, "next_swap_at_pct": 95})
        state["accounts"]["beta"].update({"current_5h_pct": 5.0, "current_7d_pct": 10.0, "next_swap_at_pct": 95})
        state["accounts"]["gamma"].update({"current_5h_pct": 100.0, "current_7d_pct": 100.0, "next_swap_at_pct": 95})
        cus.save_state(state)
        state = cus.load_state()
        usage = {"alpha": _usage(96.0, 30.0), "beta": _usage(5.0, 10.0), "gamma": _usage(100.0, 100.0)}
        moves = cus.decide_slot_swaps(state, _cfg(spread=True), usage, exclude_accounts={"alpha", "beta", "gamma"})
        assert len(moves) == 1 and moves[0]["to"] == "beta" and moves[0]["slot"] in {s1, s2}, moves
        # the lever off => the old stacking (pinned by test_lane_clustering_spread)
        off = _cfg(spread=True, **{"spread_lanes": {"one_lane_per_account_per_cycle": False}})
        assert len(cus.decide_slot_swaps(state, off, usage, exclude_accounts={"alpha", "beta", "gamma"})) == 2
    finally:
        env.restore()


def test_two_429s_in_one_cycle_both_escape_reactive_is_exempt_from_the_per_cycle_cap():
    """PR #240 review (both seats): a reactive-429 is a session failing RIGHT
    NOW, the non-deferrable class cluster_hold already exempts. With two free
    families on the target both 429d lanes escape in the same cycle; the
    distinct-family capacity check bounds them, not the C cap."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({"independent_logins": {"use_independent_logins": True}})
        s1 = env.make_slot("alpha", live=True)
        s2 = env.make_slot("alpha", live=True)
        env.make_slot("beta", live=True)
        env.plant_family("beta", "family-1", "rt-b1")
        env.plant_family("beta", "family-2", "rt-b2")
        state = cus.load_state()
        state["accounts"]["alpha"].update({"current_5h_pct": 95.0, "current_7d_pct": 30.0})
        state["accounts"]["beta"].update({"current_5h_pct": 5.0, "current_7d_pct": 10.0})
        cus.save_state(state)
        state = cus.load_state()
        moves = _reactive(env, state, _reactive_cfg(True), {"sA": s1, "sB": s2}, {"beta"})
        assert len(moves) == 2 and {m["to"] for m in moves} == {"beta"}, moves
        # ...and still bounded by families: one family => one escape, the other HOLDS
        os.remove(cus.login_family_creds_path("beta", "family-2"))
        moves = _reactive(env, state, _reactive_cfg(True), {"sA": s1, "sB": s2}, {"beta"})
        assert len(moves) == 1, moves
    finally:
        env.restore()


# --------------------------------------------------------------------------
# D. launch --lane: a lane's own claimed family is accepted; --dry-run
#    refuses before any destructive step
# --------------------------------------------------------------------------

def test_launch_lane_accepts_a_lane_that_already_holds_its_own_claimed_family():
    """2026-09-18 z-email-opus split: `cus slot move slot-7 rayi6` leased
    rayi6/family-N to slot-7; `cus launch rayi6 --lane slot-7` then refused
    with #104 because rayi6 was live on another lane. It must accept."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({"independent_logins": {"use_independent_logins": True}})
        env.make_slot("alpha", live=True)                                   # alpha live elsewhere
        lane = env.make_slot("alpha", live=False, family_id="family-1")      # the moved-to lane, idle
        env.plant_family("alpha", "family-1", "rt-a1")
        # `cus slot move` installed family-1's OWN token into the lane mount; the
        # fixture's default mount bytes are the account snapshot's (shared with
        # the live lane), which is exactly the state the guard must refuse.
        (cus.slot_path(lane) / ".credentials.json").write_text(json.dumps(
            {"claudeAiOauth": {"accessToken": "at-a1", "refreshToken": "rt-a1", "expiresAt": 2_000_000_000_000}}))
        state, config = cus.load_state(), cus.load_config()
        got = cus._launch_prepare("alpha", state, config, lane=lane, dry_run=True)
        assert got == (lane, cus.slot_path(lane), "alpha"), got
        # control 0 (PR #240 second pass): same bytes as the live lane => refused,
        # whatever the lease says
        (cus.slot_path(lane) / ".credentials.json").write_text(json.dumps(
            {"claudeAiOauth": {"accessToken": "at", "refreshToken": "rt-alpha", "expiresAt": 2_000_000_000_000}}))
        with pytest.raises(click.ClickException) as ei:
            cus._launch_prepare("alpha", cus.load_state(), config, lane=lane, dry_run=True)
        assert "SAME OAuth refresh-token family" in str(ei.value)
        (cus.slot_path(lane) / ".credentials.json").write_text(json.dumps(
            {"claudeAiOauth": {"accessToken": "at-a1", "refreshToken": "rt-a1", "expiresAt": 2_000_000_000_000}}))
        # PR #240 third pass: a lane that HOLDS the account is a restart — no
        # install runs, so neither the gate nor the lease can refuse it; only the
        # bytes can. Gate off => still accepted; lease for ANOTHER account => the
        # bytes are still distinct => accepted (the lease is bookkeeping).
        got = cus._launch_prepare("alpha", state, cus.deep_merge(config, {"independent_logins": {"use_independent_logins": False}}),
                                  lane=lane, dry_run=True)
        assert got[0] == lane
        st2 = cus.load_state(); st2["slots"][lane]["login_family"] = "beta/family-1"; cus.save_state(st2)
        assert cus._launch_prepare("alpha", cus.load_state(), config, lane=lane, dry_run=True)[0] == lane
    finally:
        env.restore()


def test_launch_dry_run_refuses_before_any_write_and_succeeds_without_writing():
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({})
        env.make_slot("alpha", live=True)
        state, config = cus.load_state(), cus.load_config()
        before = cus.load_state()
        with pytest.raises(click.ClickException) as ei:
            cus._launch_prepare("alpha", state, config, lane="slot-9", dry_run=True)
        assert "GH #104" in str(ei.value)
        assert not cus.slot_path("slot-9").exists() and "slot-9" not in cus.load_state()["slots"]
        assert cus.load_state() == before
        # a lane that would be accepted: still nothing written in dry-run
        got = cus._launch_prepare("beta", state, config, lane="slot-9", dry_run=True)
        assert got == ("slot-9", cus.slot_path("slot-9"), "beta")
        assert not cus.slot_path("slot-9").exists() and "slot-9" not in cus.load_state()["slots"]
        # auto pick: the account is decided, no slot reserved
        slot_name, _d, acct = cus._launch_prepare(None, cus.load_state(), config, dry_run=True)
        assert slot_name == "(auto)" and acct == "beta"
        assert cus.load_state() == before      # strict: the verify poll is skipped under dry-run
    finally:
        env.restore()


# ==========================================================================
# PR #240 blind review (2026-09-20): six HIGHs, each with the test it asked for.
# ==========================================================================

def test_aliased_or_missing_lease_is_a_note_and_only_shared_bytes_refuse(capsys):
    """H1 across three passes. Pass 2: an aliased lease (family reclaimed while
    this lane was idle) or a lease naming a missing store must not be trusted.
    Pass 3: neither may REFUSE a lane that holds the account either — no install
    runs, so the lease is bookkeeping; the bytes are the decision. So: with the
    lane's mount carrying the live lane's bytes => refused FOR THE BYTES; with
    distinct bytes => accepted, and the stale lease is a printed note."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({"independent_logins": {"use_independent_logins": True}})
        lane = env.make_slot("alpha", live=False, family_id="family-1")
        env.plant_family("alpha", "family-1", "rt-a1")
        live_lane = env.make_slot("alpha", live=True, family_id="family-1")   # reclaimed it
        state, config = cus.load_state(), cus.load_config()
        assert cus.leased_families("alpha", state) == {"family-1"}
        mount = cus.slot_path(lane) / ".credentials.json"                      # fixture: rt-alpha, same as live_lane
        with pytest.raises(click.ClickException) as ei:
            cus._launch_prepare("alpha", state, config, lane=lane, dry_run=True)
        assert "SAME OAuth refresh-token family" in str(ei.value)             # the bytes, not the lease
        mount.write_text(_creds_blob("rt-mine"))                                # distinct bytes
        capsys.readouterr()
        assert cus._launch_prepare("alpha", cus.load_state(), config, lane=lane, dry_run=True)[0] == lane
        out = capsys.readouterr().out
        assert "note —" in out and ("LIVE on " + live_lane) in out and "stale bookkeeping" in out
        st = cus.load_state(); st["slots"][lane]["login_family"] = "alpha/family-9"; cus.save_state(st)
        assert cus._launch_prepare("alpha", cus.load_state(), config, lane=lane, dry_run=True)[0] == lane
        out = capsys.readouterr().out
        assert "note —" in out and "family-9" in out and "missing" in out
    finally:
        env.restore()


def test_claim_leaves_an_idle_lanes_lease_and_takes_the_next_family():
    """An idle lane's lease is a hold even when its mount bytes are the
    snapshot token rather than the family's. The claim takes the next free
    family and leaves that lease recorded."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({"independent_logins": {"use_independent_logins": True}})
        mover = env.make_slot("alpha", live=True)
        env.make_slot("beta", live=True)                                # beta live elsewhere => must claim
        stale = env.make_slot("beta", live=False, family_id="family-1")  # idle lane, lease only
        env.plant_family("beta", "family-1", "rt-b1")
        env.plant_family("beta", "family-2", "rt-b2")
        assert cus.leased_families("beta", cus.load_state()) == {"family-1"}
        cus.execute_swap("beta", trigger="test", slot=mover)
        st = cus.load_state()
        assert st["slots"][mover]["login_family"] == "beta/family-2"
        assert st["slots"][stale]["login_family"] == "beta/family-1"
    finally:
        env.restore()


def test_blanked_mount_alarm_on_a_deprioritized_lane_keeps_full_severity():
    """H2. 'Can wait for a reset' is not 'can wait for a relogin'."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({})
        s1 = env.make_slot("alpha", live=True)
        (cus.slot_path(s1) / ".credentials.json").write_text(
            json.dumps({"claudeAiOauth": {"accessToken": "", "expiresAt": 0}}))
        base = cus.deep_merge(cus.DEFAULT_CONFIG, {"mode": "per_session"})
        loud = [c for c in cus.diagnose(cus.load_state(), base)
                if s1 in c.summary and c.severity == "urgent" and "blank" in c.summary]
        assert loud, "control: a blanked live mount is URGENT"
        assert loud[0].kind == "integrity"
        cfg = cus.deep_merge(base, {"session_locks": {"deprioritized_slots": [s1]}})
        after = [c for c in cus.diagnose(cus.load_state(), cfg)
                 if s1 in c.summary and c.severity == "urgent" and "blank" in c.summary]
        assert after, "the blanked-mount URGENT must survive deprioritization"
    finally:
        env.restore()


def test_trigger_0_still_evicts_a_deprioritized_lane_off_a_disabled_account():
    """H2. Eviction is an operator instruction, not a rescue from a wall."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({})
        s1 = env.make_slot("alpha", live=True)
        state = cus.load_state()
        state["accounts"]["alpha"].update({"current_5h_pct": 10.0, "current_7d_pct": 10.0})
        state["accounts"]["beta"].update({"current_5h_pct": 5.0, "current_7d_pct": 10.0})
        cus.save_state(state); state = cus.load_state()
        usage = {"alpha": _usage(10.0, 10.0), "beta": _usage(5.0, 10.0)}
        cfg = cus.deep_merge(_cfg(), {"accounts": [{"name": "alpha", "disabled": True}],
                                      "session_locks": {"deprioritized_slots": [s1]}})
        moves = cus.decide_slot_swaps(state, cfg, usage, exclude_accounts={"alpha"})
        assert len(moves) == 1 and moves[0]["gate"] == "disabled_evict" and moves[0]["slot"] == s1, moves
        cfg2 = cus.deep_merge(_cfg(), {"session_locks": {"deprioritized_slots": [s1]}})
        state["accounts"]["alpha"].update({"current_5h_pct": 96.0, "next_swap_at_pct": 95})
        assert cus.decide_slot_swaps(state, cfg2, {"alpha": _usage(96.0, 10.0), "beta": usage["beta"]},
                                     exclude_accounts={"alpha"}) == []
    finally:
        env.restore()


def test_reactive_429_holds_a_mixed_priority_lane_too():
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({})
        s1 = env.make_slot("alpha", live=True)
        state = cus.load_state()
        state["accounts"]["alpha"].update({"current_5h_pct": 95.0, "current_7d_pct": 30.0})
        state["accounts"]["beta"].update({"current_5h_pct": 5.0, "current_7d_pct": 10.0})
        cus.save_state(state); state = cus.load_state()
        orig = _stub_panes([("2good1a", "%20", s1), ("4mainsite1a", "%10", s1)])
        try:
            cfg = cus.deep_merge(_reactive_cfg(False), {"session_locks": {"deprioritized_panes": ["2good1a"]}})
            assert _reactive(env, state, cfg, {"sA": s1}, set()) == []
        finally:
            _restore_panes(orig)
    finally:
        env.restore()


def test_spread_lanes_enabled_false_also_disables_the_per_cycle_cap():
    """H5. The documented kill-switch reverts bit-for-bit, per-cycle cap included."""
    env = _Env(accounts=("alpha", "beta", "gamma"))
    try:
        env.set_config({})
        env.make_slot("alpha", live=True); env.make_slot("alpha", live=True)
        env.make_slot("beta", live=True); env.make_slot("gamma", live=True)
        env.plant_family("beta", "family-1", "rt-b1"); env.plant_family("beta", "family-2", "rt-b2")
        state = cus.load_state()
        state["accounts"]["alpha"].update({"current_5h_pct": 96.0, "current_7d_pct": 30.0, "next_swap_at_pct": 95})
        state["accounts"]["beta"].update({"current_5h_pct": 5.0, "current_7d_pct": 10.0, "next_swap_at_pct": 95})
        state["accounts"]["gamma"].update({"current_5h_pct": 100.0, "current_7d_pct": 100.0, "next_swap_at_pct": 95})
        cus.save_state(state); state = cus.load_state()
        usage = {"alpha": _usage(96.0, 30.0), "beta": _usage(5.0, 10.0), "gamma": _usage(100.0, 100.0)}
        off = cus.deep_merge(_cfg(spread=True), {"spread_lanes": {"enabled": False}})   # key left at default
        assert len(cus.decide_slot_swaps(state, off, usage, exclude_accounts={"alpha", "beta", "gamma"})) == 2
    finally:
        env.restore()


def test_view_keys_panes_on_socket_and_id():
    """H6. Two panes named %3 on two tmux servers are two panes (GH #137)."""
    cfg = {"session_locks": {"deprioritized_panes": ["2good1a"]}}
    live = [("2good1a", "%3", "slot-3", "/tmp/tmux-1000/default"),
            ("other", "%3", "slot-4", "/tmp/tmux-1000/second")]
    v = cus.deprioritized_view(cfg, live_panes=live)
    assert v["panes"][("/tmp/tmux-1000/default", "%3")] == ("2good1a", True, "slot-3")
    assert v["panes"][("/tmp/tmux-1000/second", "%3")] == ("other", False, "slot-4")
    assert v["slots"] == {"slot-3"} and v["conflicts"] == {}


def test_live_scan_visits_every_tmux_server_exactly_once(monkeypatch):
    """H6, second pass. sessions.log records the DEFAULT server as its socket
    PATH (`/tmp/tmux-1000/default` on this box), never as None — the fixture
    the first version of this test used. The requirement is every server once:
    the default server (scanned as None) must not be scanned again under its
    recorded path, or every default-server pane is counted twice."""
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)

        class R:
            returncode = 0
            stdout = "s\t%1\n"
        return R()
    monkeypatch.setattr(cus.subprocess, "run", fake_run)
    monkeypatch.setattr(cus, "tmux_is_available", lambda: True)
    monkeypatch.setattr(cus, "_default_tmux_socket_path", lambda: "/tmp/tmux-1000/default")
    monkeypatch.setattr(cus, "_parse_sessions_log", lambda: [
        {"tmux_socket": "/tmp/tmux-1000/default"},     # the real recorded value for the default server
        {"tmux_socket": "/tmp/tmux-1000/second"},
        {"tmux_socket": "/tmp/tmux-1000/default"},
        {"tmux_socket": None}])                          # a legacy 5-column row
    monkeypatch.setattr(cus, "pane_mount_name", lambda pane, sock=None: "slot-1")
    rows = cus._live_pane_slots()
    scanned = [c for c in calls if "list-panes" in c]
    assert len(scanned) == 2, scanned                                   # default once, second once
    assert sum(1 for c in scanned if "-S" in c) == 1
    assert [r[3] for r in rows] == [None, "/tmp/tmux-1000/second"]
    # ...and a conflict on the default server is counted once, not twice
    monkeypatch.setattr(cus, "_live_pane_slots", lambda tmux_socket=None: rows + [("t", "%2", "slot-1", None)])
    cus._deprio_view_cache_clear()
    v = cus.deprioritized_view({"session_locks": {"deprioritized_panes": ["s"]}})
    assert "1 normal pane(s) (t)" in v["conflicts"]["slot-1"], v["conflicts"]
    # the recorded default path is an alias key for a default-server pane
    assert v["panes"][("/tmp/tmux-1000/default", "%1")] == v["panes"][(None, "%1")]
    cus._deprio_view_cache_clear()


def test_all_digit_pane_name_is_a_pane_when_such_a_pane_is_live():
    assert cus._deprio_target_kind("3", set()) == ("slot", "slot-3")
    assert cus._deprio_target_kind("3", {"3"}) == ("pane", "3")
    assert cus._deprio_target_kind("slot-3", {"slot-3"}) == ("slot", "slot-3")


def test_dry_run_auto_pick_writes_no_state_and_touches_no_snapshot():
    """H3. STRICT on the auto path too: no state write, no token rotation."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({})
        env.make_slot("alpha", live=True)
        before = cus.load_state()
        snap = {a: (env.accounts_dir / f"account-{a}" / ".credentials.json").read_bytes() for a in ("alpha", "beta")}
        slot_name, _d, acct = cus._launch_prepare(None, cus.load_state(), cus.load_config(), dry_run=True)
        assert slot_name == "(auto)" and acct == "beta"
        assert cus.load_state() == before
        assert {a: (env.accounts_dir / f"account-{a}" / ".credentials.json").read_bytes()
                for a in ("alpha", "beta")} == snap
    finally:
        env.restore()


def test_dry_run_runs_the_gh192_check_read_only():
    """H4. The refusal the old dry-run skipped, answered without healing."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({})
        lane = env.make_slot("beta", live=False)
        link = cus.slot_path(lane) / "projects"
        if link.is_symlink() or link.exists():
            link.unlink()
        link.mkdir()
        (cus.CLAUDE_DIR / "projects" / "x.jsonl").write_text("shared")
        (link / "x.jsonl").write_text("DIVERGENT")            # unmergeable collision
        with pytest.raises(click.ClickException) as ei:
            cus._launch_prepare("beta", cus.load_state(), cus.load_config(), lane=lane, dry_run=True)
        assert "GH #192" in str(ei.value) and "read-only" in str(ei.value)
        assert (link / "x.jsonl").read_text() == "DIVERGENT"   # nothing moved or merged
        (link / "x.jsonl").write_text("shared")                # identical => the heal would dedupe it
        got = cus._launch_prepare("beta", cus.load_state(), cus.load_config(), lane=lane, dry_run=True)
        assert got[0] == lane and link.is_dir() and not link.is_symlink()   # still not healed: dry-run
    finally:
        env.restore()


def test_status_shows_the_flag_the_locks_section_and_a_mixed_lane():
    """M5. The status surface under the acceptance box."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        s1 = env.make_slot("alpha", live=True)
        env.set_config({"session_locks": {"deprioritized_slots": [s1]}})
        cus._deprio_view_cache_clear()
        r = CliRunner().invoke(cus.cli, ["status"])
        assert r.exit_code == 0, r.output
        assert "deprioritized" in r.output and f"deprioritized slot: {s1}" in r.output
        env.set_config({"session_locks": {"deprioritized_panes": ["2good1a"]}})
        orig = _stub_panes([("2good1a", "%20", s1), ("4mainsite1a", "%10", s1)])
        try:
            r = CliRunner().invoke(cus.cli, ["status"])
            assert "mixed-priority (split it)" in r.output and ("MIXED PRIORITY: " + s1) in r.output
            assert "deprioritized pane: 2good1a" in r.output
        finally:
            _restore_panes(orig)
    finally:
        env.restore()


def test_sessions_stamps_the_flag_in_json_and_text(monkeypatch):
    """M5. The sessions surface under the acceptance box."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        s1 = env.make_slot("alpha", live=True)
        env.set_config({"mode": "per_session", "session_locks": {"deprioritized_panes": ["2good1a"]}})
        live = [cus.LiveSession(session_id="sid-1", account="alpha", pane="%20", cwd="/w", started_at="",
                                last_stop_at=None, transcript_path=None, tmux_socket=None),
                cus.LiveSession(session_id="sid-2", account="alpha", pane="%10", cwd="/w", started_at="",
                                last_stop_at=None, transcript_path=None, tmux_socket=None)]
        monkeypatch.setattr(cus, "find_live_sessions", lambda account_filter=None: list(live))
        monkeypatch.setattr(cus, "pane_mount_name", lambda pane, sock=None: s1)
        names = {"%20": ("2good1a", ""), "%10": ("4mainsite1a", "")}
        monkeypatch.setattr(cus, "pane_session_and_title", lambda pane, sock=None: names[pane])
        orig = _stub_panes([("2good1a", "%20", s1), ("4mainsite1a", "%10", s1)])
        try:
            r = CliRunner().invoke(cus.cli, ["sessions", "--json"])
            assert r.exit_code == 0, r.output
            rows = {x["pane"]: x for x in json.loads(r.output)["sessions"]}
            assert rows["%20"]["deprioritized"] is True and rows["%10"]["deprioritized"] is False
            assert "split it out" in rows["%20"]["deprioritized_conflict"]
            r = CliRunner().invoke(cus.cli, ["sessions"])
            assert "MIXED PRIORITY (split it)" in r.output and "split it out" in r.output
            cus._live_pane_slots = lambda tmux_socket=None: [("2good1a", "%20", s1)]
            cus._deprio_view_cache_clear()
            monkeypatch.setattr(cus, "find_live_sessions", lambda account_filter=None: live[:1])
            r = CliRunner().invoke(cus.cli, ["sessions"])
            assert "[deprioritized: wall-and-wait]" in r.output and "MIXED" not in r.output
        finally:
            _restore_panes(orig)
    finally:
        env.restore()


def test_panes_payload_stamps_the_flag_end_to_end(monkeypatch, tmp_path):
    """M5. build_panes_payload -> apply_deprioritization_to_pane_rows, not a hand-set row."""
    from test_panes_view import _fake_env  # noqa: E402
    _fake_env(monkeypatch, tmp_path)
    reader = [{"pane": "%20", "session": "2good1a", "state": "idle", "pane_pid": 11, "profile": "claude-code"},
              {"pane": "%10", "session": "4mainsite1a", "state": "idle", "pane_pid": 12, "profile": "claude-code"}]
    monkeypatch.setattr(cus, "read_panes_from_reader", lambda include_all=True: (reader, None))
    monkeypatch.setattr(cus, "read_peer_registry", lambda: {})
    monkeypatch.setattr(cus, "load_state", lambda: {"slots": {"slot-7": {"account": "rayi5"}},
                                                    "accounts": {"rayi5": {"current_5h_pct": 1.0, "current_7d_pct": 1.0}}})
    monkeypatch.setattr(cus, "load_config", lambda: {"session_locks": {"deprioritized_panes": ["2good1a"]}})
    payload = cus.build_panes_payload(30)
    rows = {r["pane"]: r for r in payload["panes"]}
    assert rows["%20"]["deprioritized"] is True and rows["%10"]["deprioritized"] is False
    assert rows["%20"]["deprioritized_conflict"] and "split it out" in rows["%20"]["deprioritized_conflict"]
    assert "MIXED PRIORITY: slot-7" in cus.render_panes_table(payload)


# ==========================================================================
# PR #240 second pass (2026-09-20): H1 — the BYTES decide sharing. The
# invariant worth pinning: `_launch_prepare(..., dry_run=True)` refuses on
# exactly the inputs where `_live_family_would_collide` is True for the
# credentials that would actually run under the lane.
# ==========================================================================

_VALID = 2_000_000_000_000


def _creds_blob(rt: str) -> str:
    return json.dumps({"claudeAiOauth": {"accessToken": f"at-{rt}", "refreshToken": rt, "expiresAt": _VALID}})


def _guard_refuses(account, lane, state, config):
    try:
        cus._launch_prepare(account, state, config, lane=lane, dry_run=True)
        return False, ""
    except click.ClickException as e:
        return True, str(e)


@pytest.mark.parametrize("mode", ["hybrid", "per_session"])
def test_launch_guard_refuses_exactly_when_the_running_bytes_would_collide(mode):
    """The Opus seat's two counterexamples plus the shared-mount blind spot,
    each in both directions. For every case: refused ⇔ _live_family_would_collide
    on the credentials the lane would run — never ⇔ a lease or a legacy store."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({"independent_logins": {"use_independent_logins": True}})
        live_lane = env.make_slot("alpha", live=True)                    # mount carries rt-alpha
        lane = env.make_slot("alpha", live=False)                        # holds alpha, idle
        mount = cus.slot_path(lane) / ".credentials.json"
        config = cus.load_config()

        # (a) a LEGACY per-slot store exists — used to short-circuit the whole check
        legacy = cus.login_store_dir("alpha", lane); legacy.mkdir(parents=True, exist_ok=True)
        cus.login_store_creds_path("alpha", lane).write_text(_creds_blob("rt-legacy"))
        assert cus.has_independent_login("alpha", lane)
        for rt, expect in (("rt-alpha", True), ("rt-legacy", False)):
            mount.write_text(_creds_blob(rt))
            state = cus.load_state()
            collide = cus._live_family_would_collide("alpha", mount, lane, state, config)
            assert collide is expect
            refused, msg = _guard_refuses("alpha", lane, state, config)
            assert refused is collide, (rt, msg)
            if refused:
                assert "SAME OAuth refresh-token family" in msg

        # (b) lease verified (own family, store present, no other live lease) but
        #     the MOUNT carries the live lane's family
        env.plant_family("alpha", "family-2", "rt-a2")
        st = cus.load_state(); st["slots"][lane]["login_family"] = "alpha/family-2"; cus.save_state(st)
        for rt, expect in (("rt-alpha", True), ("rt-a2", False)):
            mount.write_text(_creds_blob(rt))
            state = cus.load_state()
            collide = cus._live_family_would_collide("alpha", mount, lane, state, config)
            assert collide is expect
            refused, msg = _guard_refuses("alpha", lane, state, config)
            assert refused is collide, (rt, msg)

        cus._write_family_provenance("alpha", "family-2", None)
        # (c) the SHARED mount as the other consumer: no live slot at all, bare
        #     sessions ride ~/.claude on alpha, invisible to mount_in_use
        env.live_slots.clear(); cus._OCCUPIED_SLOTS_CACHE.clear()
        st = cus.load_state(); st["active"] = "alpha"; cus.save_state(st)
        env.set_config({"mode": mode, "independent_logins": {"use_independent_logins": True}})
        config = cus.load_config()
        cus.CREDS_JSON.write_text(_creds_blob("rt-shared"))
        for rt, expect in (("rt-shared", True), ("rt-a2", False)):
            mount.write_text(_creds_blob(rt))
            state = cus.load_state()
            refused, msg = _guard_refuses("alpha", lane, state, config)
            assert refused is expect, (rt, msg)
            if mode == "hybrid":
                assert cus._live_family_would_collide("alpha", mount, lane, state, config) is expect
            else:
                assert cus._live_family_would_collide("alpha", mount, lane, state, config, launch=True) is expect
    finally:
        env.restore()


def test_launch_lane_that_would_install_takes_a_free_family_or_refuses_on_exhaustion(capsys):
    """H4. When the lane does NOT hold the account, dry-run mirrors the
    executor's source selection: a free pooled family (distinct bytes) is
    accepted; the same family sharing bytes with the live lane is refused; no
    family and no legacy store is the pool-exhausted refusal the real launch
    would raise AFTER the old dry-run said "safe"."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({"independent_logins": {"use_independent_logins": True}})
        env.make_slot("alpha", live=True)                                # alpha live elsewhere
        lane = env.make_slot("beta", live=False)                         # idle lane on beta
        config = cus.load_config()
        refused, msg = _guard_refuses("alpha", lane, cus.load_state(), config)
        assert refused and "no free independent login family" in msg and "GH #104" in msg
        env.plant_family("alpha", "family-1", "rt-a1")                   # distinct family free
        refused, msg = _guard_refuses("alpha", lane, cus.load_state(), config)
        assert not refused, msg
        assert "distinct family (pooled-family: family-1)" in capsys.readouterr().out
        cus.login_family_creds_path("alpha", "family-1").write_text(_creds_blob("rt-alpha"))  # shares the live lane's bytes
        refused, msg = _guard_refuses("alpha", lane, cus.load_state(), config)
        # The shared generation is taken by the mount fingerprint, so the
        # picker refuses before the byte-collision check.
        assert refused and "no free independent login family" in msg
    finally:
        env.restore()


def test_dry_run_blank_source_refuses_and_dead_shaped_held_mount_only_warns(capsys):
    """H4 / the new MEDIUM. A blank-shaped install source is the #141 refusal
    the real launch raises after the old dry-run return. A lane that already
    holds the account with a blank-shaped mount is NOT refused — the real
    launch heals it from a claimable family — but the warning names whether
    that heal has a family to use."""
    env = _Env(accounts=("alpha", "beta"))
    try:
        env.set_config({"independent_logins": {"use_independent_logins": True}})
        st = cus.load_state(); st["active"] = "beta"; cus.save_state(st)   # alpha not live anywhere, shared mount included
        lane = env.make_slot("beta", live=False)
        (env.accounts_dir / "account-alpha" / ".credentials.json").write_text(
            json.dumps({"claudeAiOauth": {"accessToken": "", "expiresAt": 0}}))   # blank snapshot
        refused, msg = _guard_refuses("alpha", lane, cus.load_state(), cus.load_config())
        assert refused and ("blank-shaped" in msg or "dead-shaped" in msg), msg
        # a lane HOLDING alpha with a blank-shaped mount: accepted with a warning
        held = env.make_slot("alpha", live=False)
        (cus.slot_path(held) / ".credentials.json").write_text(
            json.dumps({"claudeAiOauth": {"accessToken": "", "expiresAt": 0}}))
        got = cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=held, dry_run=True)
        out = capsys.readouterr().out
        assert got[0] == held and "WARNING" in out and "NO family is free" in out
        env.plant_family("alpha", "family-1", "rt-a1")
        cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=held, dry_run=True)
        assert "'family-1' is free" in capsys.readouterr().out
    finally:
        env.restore()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


# ==========================================================================
# PR #240 third pass (2026-09-20): a restart of a lane that already holds the
# account must proceed on clean bytes (dry-run AND real), and the two
# tracebacks after "Safe to proceed" are refusals / click errors.
# ==========================================================================

def _isolate_claude_json(env):
    """The real launch's .claude.json sync reads cus.CLAUDE_JSON; keep it in the
    throwaway tree (absent => the sync is skipped) rather than the operator's."""
    saved = cus.CLAUDE_JSON
    cus.CLAUDE_JSON = env.accounts_dir / "claude.json"
    return saved


def test_restart_of_a_lane_that_holds_the_account_proceeds_on_clean_bytes_dry_and_real(capsys):
    """Item 1, both seats. The lane holds alpha with DISTINCT bytes; its lease is
    dangling (store retired while idle), then aliased (a live lane leases the
    same family), then absent with the gate off and the lane itself LIVE
    (Sonnet's repro). All four: accepted, dry-run and real; the mount is untouched."""
    env = _Env(accounts=("alpha", "beta"))
    saved_cj = _isolate_claude_json(env)
    try:
        env.set_config({"independent_logins": {"use_independent_logins": True}})
        live_lane = env.make_slot("alpha", live=True, family_id="family-2")
        env.plant_family("alpha", "family-2", "rt-a2")
        lane = env.make_slot("alpha", live=False, family_id="family-7")       # dangling: no family-7 store
        mount = cus.slot_path(lane) / ".credentials.json"
        mount.write_text(_creds_blob("rt-mine"))                              # distinct from rt-alpha / rt-a2
        for label, lease in (("dangling", "alpha/family-7"), ("aliased", "alpha/family-2")):
            st = cus.load_state(); st["slots"][lane]["login_family"] = lease; cus.save_state(st)
            assert cus._live_family_would_collide("alpha", mount, lane, cus.load_state(), cus.load_config()) is False
            for dry in (True, False):
                before = mount.read_bytes()
                got = cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane, dry_run=dry)
                assert got[0] == lane, (label, dry, got)
                assert mount.read_bytes() == before, (label, dry)             # restart: no install
                out = capsys.readouterr().out
                assert "restart, no install" in out and "note —" in out, (label, dry, out)
        # Sonnet's repro: gate OFF, the lane itself is the live mount, no lease
        env.set_config({})
        st = cus.load_state(); st["slots"][lane].pop("login_family", None); cus.save_state(st)
        env.live_slots.add(lane); cus._OCCUPIED_SLOTS_CACHE.clear()
        for dry in (True, False):
            got = cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane, dry_run=dry)
            assert got[0] == lane, (dry, got)
        # ...and the same restart with SHARED bytes is still refused, dry and real
        mount.write_text(_creds_blob("rt-alpha"))
        for dry in (True, False):
            with pytest.raises(click.ClickException) as ei:
                cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane, dry_run=dry)
            assert "SAME OAuth refresh-token family" in str(ei.value)
    finally:
        cus.CLAUDE_JSON = saved_cj
        env.restore()


def test_missing_mount_creds_is_a_refusal_in_dry_run_and_a_click_error_for_real():
    """Item 2 (H4-1). State says the lane holds an account, the mount's
    .credentials.json is gone: the old dry-run said "Safe to proceed" and the
    real launch died with a raw FileNotFoundError."""
    env = _Env(accounts=("alpha", "beta"))
    saved_cj = _isolate_claude_json(env)
    try:
        env.set_config({"independent_logins": {"use_independent_logins": True}})
        st = cus.load_state(); st["active"] = "beta"; cus.save_state(st)
        lane = env.make_slot("alpha", live=False)
        (cus.slot_path(lane) / ".credentials.json").unlink()
        with pytest.raises(click.ClickException) as ei:
            cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane, dry_run=True)
        assert ".credentials.json" in str(ei.value) and "FileNotFoundError" in str(ei.value)
        with pytest.raises(click.ClickException) as ei:                        # not FileNotFoundError
            cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane, dry_run=False)
        assert "missing" in str(ei.value)
    finally:
        cus.CLAUDE_JSON = saved_cj
        env.restore()


def test_pool_exhaustion_at_the_claim_probe_is_a_click_error_not_a_traceback():
    """Item 2 (H4-2). Dry-run sees a free family and passes (the grant probe is
    declared not covered); the executor's probe retires it and raises a plain
    RuntimeError, which used to escape `cus launch --lane` as a stack trace."""
    env = _Env(accounts=("alpha", "beta"))
    saved_cj = _isolate_claude_json(env)
    saved_claim = cus.claim_verified_login_family
    try:
        env.set_config({"independent_logins": {"use_independent_logins": True}})
        env.make_slot("alpha", live=True)                                     # alpha live elsewhere
        lane = env.make_slot("beta", live=False)
        env.plant_family("alpha", "family-1", "rt-a1")
        assert cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane, dry_run=True)[0] == lane
        cus.claim_verified_login_family = lambda *a, **k: None                # the probe retired the pool
        with pytest.raises(click.ClickException) as ei:
            cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane, dry_run=False)
        assert "pool exhausted" in str(ei.value) and "login-mount alpha" in str(ei.value)
    finally:
        cus.claim_verified_login_family = saved_claim
        cus.CLAUDE_JSON = saved_cj
        env.restore()


def test_per_session_launch_claims_family_beside_bare_sessions():
    env = _Env(accounts=("alpha", "beta"))
    saved_cj = _isolate_claude_json(env)
    try:
        env.set_config({"mode": "per_session", "independent_logins": {"use_independent_logins": True}})
        lane = env.make_slot("beta", live=False)
        state = cus.load_state()
        state["active"] = "alpha"
        cus.save_state(state)
        cus.CREDS_JSON.write_text(_creds_blob("rt-alpha"))
        config = cus.load_config()
        # Ordinary slot moves still require a detectable shared holder.
        assert not cus._account_held_by_other_live_mount(state, "alpha", lane, config)
        refused, msg = _guard_refuses("alpha", lane, state, config)
        assert refused and "cus login-mount alpha" in msg and "slot move" not in msg
        env.plant_family("alpha", "family-1", "rt-distinct")
        cus._write_family_provenance("alpha", "family-1", None)
        assert not _guard_refuses("alpha", lane, state, config)[0]
        cus._launch_prepare("alpha", state, config, lane=lane, dry_run=False)
        creds = cus.read_json(cus.mount_creds_path(cus.slot_path(lane)))
        assert cus._credential_refresh_token(creds) == "rt-distinct"
    finally:
        cus.CLAUDE_JSON = saved_cj
        env.restore()


def test_socket_log_warning_throttled(monkeypatch, capsys):
    def unreadable():
        raise OSError("unreadable")

    monkeypatch.setattr(cus, "_next_socket_read_warning", 0.0)
    monkeypatch.setattr(cus, "tmux_is_available", lambda: True)
    monkeypatch.setattr(cus, "_default_tmux_socket_path", lambda: None)
    monkeypatch.setattr(cus, "_parse_sessions_log", unreadable)
    monkeypatch.setattr(cus.subprocess, "run", lambda *a, **kw: cus.subprocess.CompletedProcess([], 0, ""))
    for now, expected in [(10, True), (309, False), (310, True)]:
        monkeypatch.setattr(cus.time, "monotonic", lambda: now)
        assert cus._live_pane_slots() == []
        assert ("could not read sessions.log" in capsys.readouterr().out) is expected


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("shared", ["rt-alpha", "rt-refreshed"])
def test_per_session_blank_restart_protects_shared_snapshot(dry_run, force, shared):
    env = _Env()
    saved = _isolate_claude_json(env)
    try:
        env.set_config({"mode": "per_session", "independent_logins": {"use_independent_logins": False}})
        lane = env.make_slot("alpha", live=False)
        mount = cus.mount_creds_path(cus.slot_path(lane))
        cus.CREDS_JSON.write_text(_creds_blob(shared))
        mount.write_text("{}")
        with pytest.raises(click.ClickException, match="GH #104") as exc:
            cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane, force=force, dry_run=dry_run)
        assert "bare sessions cannot be detected" in str(exc.value)
        assert mount.read_text() == "{}"
    finally:
        cus.CLAUDE_JSON = saved
        env.restore()


def test_per_session_auto_prefers_idle_alternative():
    env = _Env()
    try:
        env.set_config({"mode": "per_session", "per_session": {"lane_sharing": True}})
        env.make_slot("beta", live=False)
        state = cus.load_state()
        state["accounts"]["beta"]["current_5h_pct"] = 40
        assert cus._launch_prepare("auto", state, cus.load_config(), dry_run=True)[2] == "beta"
        del state["accounts"]["beta"]
        assert cus.pick_launch_account(state, cus.load_config()) is None
    finally:
        env.restore()


def test_per_session_reserved_account_explanation():
    env = _Env()
    try:
        env.set_config({"mode": "per_session"})
        refused, msg = _guard_refuses("alpha", None, cus.load_state(), cus.load_config())
        assert refused and "shared mount" in msg and "bare sessions cannot be detected" in msg
        assert "cus login-mount alpha" in msg and "--lane" in msg
        assert all(s not in msg for s in ("launch auto", "lane_sharing", "--force"))
    finally:
        env.restore()


def test_launch_force_help_limits():
    result = CliRunner().invoke(cus.launch_cmd, ["--help"])
    assert result.exit_code == 0
    assert "per_session shared account reservation" in " ".join(result.output.split())
    assert "does not bypass independent login checks" in " ".join(result.output.split())


@pytest.mark.parametrize("mode", ["per_session", "hybrid", "global"])
def test_aged_family_refusal_does_not_suggest_slot_move(mode):
    env = _Env()
    try:
        env.set_config({"mode": mode, "independent_logins": {"use_independent_logins": True}})
        lane = env.make_slot("beta", live=False)
        env.plant_family("alpha", "family-1", "rt-distinct")
        cus.write_json(cus.login_family_provenance_path("alpha", "family-1"),
                       {"minted_ts": "2000-01-01T00:00:00Z"})
        config = cus.load_config()
        assert cus._family_past_wall("alpha", "family-1", config)
        refused, msg = _guard_refuses("alpha", lane, cus.load_state(), config)
        assert "verified claim may still accept" in msg and "free_count_excludes_past_wall" in msg
        assert refused and "slot move" not in msg and "cus login-mount alpha" in msg
    finally:
        env.restore()


def test_per_session_forced_install_still_checks_pool():
    env = _Env()
    saved = _isolate_claude_json(env)
    try:
        env.set_config({"mode": "per_session", "independent_logins": {"use_independent_logins": True}})
        lane = env.make_slot("beta", live=False)
        with pytest.raises(click.ClickException, match="pool exhausted") as exc:
            cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane, force=True)
        assert "slot move" not in str(exc.value) and "bare sessions cannot be detected" in str(exc.value)
    finally:
        cus.CLAUDE_JSON = saved
        env.restore()


def test_single_configured_account_can_launch():
    env = _Env(accounts=("alpha",))
    saved = _isolate_claude_json(env)
    try:
        env.set_config({"mode": "per_session"})
        state, config = cus.load_state(), cus.load_config()
        assert cus._launch_prepare("auto", state, config, dry_run=True)[2] == "alpha"
        assert cus._launch_prepare("alpha", state, config)[2] == "alpha"
        config["accounts"] = [{"name": "beta", "disabled": True}]
        assert _guard_refuses("alpha", None, cus.load_state(), config)[0]
    finally:
        cus.CLAUDE_JSON = saved
        env.restore()


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("shared", ["rt-alpha", "rt-refreshed"])
@pytest.mark.parametrize("placement", ["new", "idle", "auto"])
def test_force_cannot_place_shared_snapshot(placement, shared, dry_run):
    env = _Env()
    saved = _isolate_claude_json(env)
    try:
        env.set_config({"mode": "per_session", "independent_logins": {"use_independent_logins": False}})
        cus.CREDS_JSON.write_text(_creds_blob(shared))
        lane = env.make_slot("beta", live=False) if placement == "idle" else None
        if placement == "new":
            lane = "slot-9"
        with pytest.raises(click.ClickException, match="GH #104"):
            cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane,
                                force=True, dry_run=dry_run)
        if placement == "idle":
            assert cus.load_state()["slots"][lane]["account"] == "beta"
    finally:
        cus.CLAUDE_JSON = saved
        env.restore()


@pytest.mark.parametrize("gate", [True, False])
@pytest.mark.parametrize("dry_run", [False, True])
def test_forced_restart_checks_running_login(gate, dry_run):
    env = _Env()
    saved = _isolate_claude_json(env)
    try:
        env.set_config({"mode": "per_session", "independent_logins": {"use_independent_logins": gate}})
        lane = env.make_slot("alpha", live=False)
        cus.CREDS_JSON.write_text(_creds_blob("rt-alpha"))
        with pytest.raises(click.ClickException, match="SAME OAuth"):
            cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane,
                                force=True, dry_run=dry_run)
        cus.CREDS_JSON.write_text(_creds_blob("rt-rotated"))
        with pytest.raises(click.ClickException, match="shared mount"):
            cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane,
                                force=True, dry_run=dry_run)
    finally:
        cus.CLAUDE_JSON = saved
        env.restore()


def test_auto_pinned_to_second_live_lane():
    env = _Env()
    try:
        env.set_config({"mode": "per_session", "per_session": {"lane_sharing": True},
                        "independent_logins": {"use_independent_logins": False}})
        env.make_slot("alpha", live=True)
        lane = env.make_slot("beta", live=True)
        state = cus.load_state()
        state["accounts"]["beta"]["current_5h_pct"] = 40
        assert cus._launch_prepare("auto", state, cus.load_config(), lane=lane, dry_run=True)[2] == "beta"
    finally:
        env.restore()


def test_auto_reports_expired_accounts_without_reservation():
    env = _Env()
    try:
        env.set_config({"mode": "per_session"})
        state = cus.load_state()
        for entry in state["accounts"].values():
            entry["token_expired"] = True
        refused, msg = _guard_refuses("auto", None, state, cus.load_config())
        assert refused and "expired" in msg and "login-mount" not in msg
    finally:
        env.restore()


@pytest.mark.parametrize("mode", ["hybrid", "global"])
def test_lock_advice_in_other_modes(mode):
    env = _Env()
    try:
        env.set_config({"mode": mode, "session_locks": {"locked_slots": ["slot-9"]}})
        refused, msg = _guard_refuses("beta", "slot-9", cus.load_state(), cus.load_config())
        assert refused and "--force" in msg and "cus unlock" in msg
    finally:
        env.restore()


def test_auto_skips_blank_join():
    env = _Env()
    try:
        env.set_config({"mode": "per_session", "per_session": {"lane_sharing": True}})
        blank = env.make_slot("alpha", live=True)
        healthy = env.make_slot("beta", live=True)
        cus.mount_creds_path(cus.slot_path(blank)).write_text("{}")
        state = cus.load_state()
        state["accounts"]["beta"]["current_5h_pct"] = 40
        assert cus._launch_prepare("auto", state, cus.load_config(), dry_run=True)[0] == healthy
    finally:
        env.restore()


def test_recovery_advice_matches_source():
    env = _Env()
    try:
        env.set_config({"mode": "per_session", "per_session": {"lane_sharing": True},
                        "independent_logins": {"use_independent_logins": False}})
        state, config = cus.load_state(), cus.load_config()
        env.live_slots.add(cus.CLAUDE_DIR.name)
        cus.CREDS_JSON.write_text("{}")
        refused, msg = _guard_refuses("alpha", None, state, config)
        assert refused and "relogin alpha" in msg and "switch alpha" not in msg
        (cus.ACCOUNTS_DIR / "account-beta" / ".credentials.json").write_text("{}")
        refused, msg = _guard_refuses("beta", "slot-9", state, config)
        assert refused and "relogin beta" in msg and "login-mount" not in msg
    finally:
        env.restore()


def test_auto_explains_past_due_without_provisioning():
    env = _Env()
    try:
        env.set_config({"mode": "per_session"})
        state = cus.load_state()
        state["accounts"]["alpha"]["subscription_past_due"] = True
        state["accounts"]["beta"]["token_expired"] = True
        refused, msg = _guard_refuses("auto", None, state, cus.load_config())
        assert refused and "past due" in msg and "login-mount" not in msg
        refused, msg = _guard_refuses("alpha", None, state, cus.load_config())
        assert refused and "--force" in msg
    finally:
        env.restore()


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("force", [True, False])
@pytest.mark.parametrize("gate", [True, False])
@pytest.mark.parametrize("source", ["idle", "blank", "beta", "dead", "alive", "unknown"])
def test_reserved_launch_refuses_rotated_copy(monkeypatch, source, gate, force, dry_run):
    env = _Env()
    saved = _isolate_claude_json(env)
    try:
        env.set_config({"mode": "per_session", "independent_logins": {"use_independent_logins": gate}})
        lane = "slot-9" if source == "blank" else env.make_slot(
            "alpha" if source == "idle" else "beta", live=False)
        if source != "idle":
            args = [lane, "alpha"] if source in ("blank", "beta") else ["alpha"]
            result = CliRunner().invoke(cus.cli, ["login-mount", *args, "--from-existing"])
            assert result.exit_code == 0, result.output
        cus.CREDS_JSON.write_text(_creds_blob("rt-rotated"))
        calls = []

        def probe(rt):
            calls.append(rt)
            return source, {"access_token": "fake-access", "refresh_token": "fake-next", "expires_in": 3600}

        monkeypatch.setattr(cus, "_oauth_refresh_grant", probe)
        with pytest.raises(click.ClickException, match="shared mount"):
            cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane,
                                force=force, dry_run=dry_run)
        assert not calls
    finally:
        cus.CLAUDE_JSON = saved
        env.restore()


@pytest.mark.parametrize("pool", [True, False])
def test_reserved_launch_restarts_separately_issued_login(pool):
    env = _Env()
    saved = _isolate_claude_json(env)
    try:
        env.set_config({"mode": "per_session", "independent_logins": {"use_independent_logins": True}})
        lane = env.make_slot("alpha", live=False, family_id="family-1" if pool else None)
        mount = cus.mount_creds_path(cus.slot_path(lane))
        mount.write_text(_creds_blob("rt-own"))
        if pool:
            env.plant_family("alpha", "family-1", "rt-own")
            cus._write_family_provenance("alpha", "family-1", None)
        else:
            cus.login_store_dir("alpha", lane).mkdir(parents=True)
            cus.login_store_creds_path("alpha", lane).write_bytes(mount.read_bytes())
            cus.write_login_provenance("alpha", lane, None)
        for dry in (True, False):
            assert cus._launch_prepare("alpha", cus.load_state(), cus.load_config(),
                                       lane=lane, dry_run=dry)[0] == lane
    finally:
        cus.CLAUDE_JSON = saved
        env.restore()


@pytest.mark.parametrize("verify", [True, False])
def test_reserved_claim_skips_copy_before_separate_family(verify):
    env = _Env()
    saved = _isolate_claude_json(env)
    try:
        env.set_config({"mode": "per_session", "independent_logins": {
            "use_independent_logins": True, "verify_family_on_claim": verify}})
        lane = env.make_slot("beta", live=False)
        env.plant_family("alpha", "family-1", "rt-alpha")
        cus._write_family_provenance("alpha", "family-1", None, bootstrapped=True)
        env.plant_family("alpha", "family-2", "rt-own")
        cus._write_family_provenance("alpha", "family-2", None)
        cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane)
        assert cus.slot_leased_family(cus.load_state(), lane) == ("alpha", "family-2")
    finally:
        cus.CLAUDE_JSON = saved
        env.restore()


@pytest.mark.parametrize("missing", ["record", "shared", "match"])
def test_reserved_restart_requires_evidence(missing):
    env = _Env()
    try:
        env.set_config({"mode": "per_session", "independent_logins": {"use_independent_logins": True}})
        lane = env.make_slot("alpha", live=False, family_id="family-1")
        env.plant_family("alpha", "family-1", "rt-own")
        if missing != "record":
            cus._write_family_provenance("alpha", "family-1", None)
        if missing != "match":
            cus.mount_creds_path(cus.slot_path(lane)).write_text(_creds_blob("rt-own"))
        if missing == "shared":
            cus.CREDS_JSON.unlink()
            cus.CREDS_JSON.mkdir()
        with pytest.raises(click.ClickException, match="shared mount"):
            cus._launch_prepare("alpha", cus.load_state(), cus.load_config(), lane=lane, dry_run=True)
    finally:
        env.restore()
