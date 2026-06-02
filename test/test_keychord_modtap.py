import ast
from collections import OrderedDict
from typing import cast

import pytest

from libqtile import hook
from libqtile.backend.x11.core import Core  # type: ignore
from libqtile.config import Key, KeyChord
from libqtile.confreader import Config
from libqtile.lazy import lazy


def _raw_eval(manager, expr: str) -> str:
    ok, result = manager.c.eval(expr)
    assert ok, result
    return result


def _qeval(manager, expr: str):
    result = _raw_eval(manager, expr)
    try:
        return ast.literal_eval(result)
    except (ValueError, SyntaxError):
        return result


def _qexec(manager, expr: str) -> None:
    _raw_eval(manager, expr)


def _lookup_key(key: Key | KeyChord) -> tuple[int, int]:
    return Core.lookup_key(None, key)  # type: ignore[arg-type]


def _press(manager, key: Key, mask_override: int | None = None) -> None:
    keysym, mask = _lookup_key(key)
    if mask_override is not None:
        mask = mask_override
    _qexec(manager, f"self.process_key_event({keysym}, {mask})")


def _release_pending(manager) -> None:
    _qexec(
        manager,
        "self._execute_pending_binding();",
    )
def _mod_mask_for(manager, mod_name: str, sample_keysym: str = "semicolon") -> int:
    # Get mask for a representative modified key
    return _lookup_key(Key([mod_name], sample_keysym))[1]


def _mk_chord_config(leader_key: str, leader_mod: str, label: str):
    # Build a Config subclass for a generic leader chord with semicolon plain+modified and period plain only
    class _Cfg(Config):
        @staticmethod
        def _marker(tag):
            from libqtile.lazy import lazy as _lazy

            @_lazy.function
            def _log(q):  # type: ignore
                q.markers.append(tag)

            return _log()

        keys = cast(
            list[Key],
            [
                KeyChord(
                    [],
                    leader_key,
                    [
                        Key([], "semicolon", _marker(f"{label}_plain")),
                        Key([leader_mod], "semicolon", _marker(f"{label}_mod")),
                        Key([], leader_key, _marker(f"{label}_leader")),
                        Key([], "period", _marker(f"{label}_period_plain")),
                    ],
                    name=label.upper(),
                    on_release=True,
                )
            ],
        )

        @hook.subscribe.startup
        def _init_markers():  # type: ignore
            from libqtile import qtile

            qtile.markers = []

    return _Cfg

CHORD_DEFS: "OrderedDict[str, tuple[str, str]]" = OrderedDict([
    # label: (leader_key, leader_mod)
    ("ctrl", ("Control_L", "control")),
    ("ctrl_r", ("Control_R", "control")),
    ("alt", ("ISO_Level3_Shift", "mod5")),
    ("alt_l", ("Alt_L", "mod1")),
    ("alt_r", ("Alt_R", "mod1")),
    ("super_l", ("Super_L", "mod4")),
    ("super", ("Super_R", "mod4")),
    ("menu", ("Menu", "mod3")),
])

# Build config classes once from single source
CHORD_CONFIGS = {lbl: _mk_chord_config(*CHORD_DEFS[lbl], lbl) for lbl in CHORD_DEFS}


@pytest.mark.parametrize(
    "manager,label",
    [(CHORD_CONFIGS[lbl], lbl) for lbl in CHORD_DEFS.keys()],
    indirect=["manager"],
)
def test_chord_plain_and_modified_semicolon(manager, label):
    # Enter chord on release
    # Leader key name is embedded in the config's chord ungrab key; use first chord to get keysym name via backend
    # For tests, we can just use the first key in config that has KeyChord with on_release
    # However, we don't need the name anymore here—configs grab the chord; we just press by name we used to build class
    # So simplify: derive leader key name from label
    leader_key, leader_mod = CHORD_DEFS[label]
    _press(manager, Key([], leader_key))
    _release_pending(manager)
    # Leader keysym should match backend lookup of active chord
    leader_sym, _ = _lookup_key(Key([], leader_key))
    backend_leader = _qeval(manager, "self.core.lookup_key(self.chord_stack[-1])[0]")
    assert backend_leader == leader_sym

    # 1) Tap semicolon (no modifier) -> plain submapping
    _press(manager, Key([], "semicolon"))
    assert f"{label}_plain" in _qeval(manager, "self.markers")

    # Reset
    _qexec(manager, "self.markers = []")

    # 2) Hold leader again (simulate via mask) -> modified submapping
    mod_mask = _mod_mask_for(manager, leader_mod, "semicolon")
    _press(manager, Key([], leader_key))
    _release_pending(manager)
    _press(manager, Key([leader_mod], "semicolon"), mask_override=mod_mask)
    _release_pending(manager)
    assert f"{label}_mod" in _qeval(manager, "self.markers")

    # Reset
    _qexec(manager, "self.markers = []")

    # 3) Strict behavior: if a modifier is held and no modified mapping exists (period), nothing fires
    _press(manager, Key([], leader_key))
    _release_pending(manager)
    mod_mask = _mod_mask_for(manager, leader_mod, "period")
    _press(manager, Key([], "period"), mask_override=mod_mask)
    assert _qeval(manager, "self.markers") == []


class ActivateOnReleaseConfig(Config):
    @lazy.function
    def _flag(self):  # type: ignore
        self.test_events.append("enter")

    keys = cast(
        list[Key],
        [
            KeyChord([], "space", [Key([], "x", _flag())], name="AOR", on_release=True),
            Key([], "z", _flag()),
        ],
    )

    @hook.subscribe.startup
    def _init_events():  # type: ignore
        from libqtile import qtile
        qtile.test_events = []


@pytest.mark.parametrize("manager", [ActivateOnReleaseConfig], indirect=True)
def test_activate_on_release_flow(manager):
    # Enter chord on release
    _press(manager, Key([], "space"))
    _release_pending(manager)
    assert _qeval(manager, "len(self.chord_stack)") == 1
    # Execute sub key inside chord
    _press(manager, Key([], "x"))
    assert _qeval(manager, "self.test_events") == ["enter"]
    # Cancel pending activation via intervening key
    _qexec(manager, "self.test_events = []")
    _press(manager, Key([], "space"))
    _press(manager, Key([], "z"))
    _release_pending(manager)
    _press(manager, Key([], "x"))
    assert _qeval(manager, "self.test_events") == ["enter"]
    # Re-grabbing keys clears pending state
    _press(manager, Key([], "space"))
    _qexec(manager, "self.grab_keys()")
    assert _qeval(manager, "(self._pending_binding, self._pending_keysym)") == (None, None)


class DualRoleConfig(Config):
    keys = cast(
        list[Key],
        [
            KeyChord(
                ["mod4"],
                "space",
                [Key([], "Control_L", lazy.function(lambda q: q.calls.append("tap")))],
                name="dual-space",
                on_release=False,
            ),
            KeyChord(
                ["mod4"],
                "Tab",
                [
                    Key([], "Control_L", lazy.function(lambda q: q.calls.append("tap"))),
                    Key(["control"], "b", lazy.function(lambda q: q.calls.append("ctrl_b"))),
                ],
                name="dual-tab",
                on_release=False,
            ),
        ],
    )

    @hook.subscribe.startup
    def _init_calls():  # type: ignore
        from libqtile import qtile
        qtile.calls = []


@pytest.mark.parametrize("manager", [DualRoleConfig], indirect=True)
def test_dual_role_tap_and_hold(manager):
    mod4_mask = _lookup_key(Key(["mod4"], "space"))[1]
    ctrl_mask = _lookup_key(Key(["control"], "b"))[1]

    # Immediate tap when no sibling uses the modifier (release mod4 before tap)
    _press(manager, Key(["mod4"], "space"))
    _press(manager, Key([], "Control_L"))
    assert _qeval(manager, "self.calls") == ["tap"]
    assert _qeval(manager, "len(self.chord_stack)") == 0
    # Modifier hold defers until actually used
    _qexec(manager, "self.calls = []")
    _press(manager, Key(["mod4"], "Tab"))
    _press(manager, Key([], "Control_L"), mask_override=mod4_mask)
    _press(manager, Key(["control"], "b"), mask_override=ctrl_mask)
    _qexec(manager, "self._execute_pending_binding()")
    assert _qeval(manager, "self.calls") == ["ctrl_b"]
    assert _qeval(manager, "len(self.chord_stack)") == 0
    # If the modifier never used, deferred tap executes on release (release mod4 before tap)
    _qexec(manager, "self.calls = []")
    _press(manager, Key(["mod4"], "Tab"))
    _press(manager, Key([], "Control_L"))
    _qexec(manager, "self._execute_pending_binding()")
    assert _qeval(manager, "self.calls") == ["tap"]
    assert _qeval(manager, "len(self.chord_stack)") == 0




class GlobalModTapConfig(Config):
    keys = cast(
        list[Key],
        [
            Key([], "Control_L", lazy.function(lambda q: q.calls.append("tap"))),
            Key(["control"], "b", lazy.function(lambda q: q.calls.append("ctrl_b"))),
        ],
    )

    @hook.subscribe.startup
    def _init_calls():  # type: ignore
        from libqtile import qtile
        qtile.calls = []


class ChordModTapConfig(Config):
    keys = cast(
        list[Key],
        [
            Key([], "Control_L", lazy.function(lambda q: q.calls.append("tap"))),
            KeyChord(
                ["control"],
                "space",
                [Key([], "x", lazy.function(lambda q: q.calls.append("chord")))],
                name="CTRL_SPACE",
                on_release=True,
            ),
        ],
    )

    @hook.subscribe.startup
    def _init_calls():  # type: ignore
        from libqtile import qtile
        qtile.calls = []




@pytest.mark.parametrize("manager", [GlobalModTapConfig], indirect=True)
def test_modifier_lookup_matches_backend(manager):
    ctrl_sym, _ = _lookup_key(Key([], "Control_L"))
    ctrl_codes = _qeval(manager, f"list(self.core.conn.keysym_to_keycode({ctrl_sym}))")
    assert ctrl_codes
    mods = [m for kc in ctrl_codes if (m := _qeval(manager, f"self.core.conn.get_modifier({kc})"))]
    assert "control" in mods

    a_sym, _ = _lookup_key(Key([], "a"))
    a_codes = _qeval(manager, f"list(self.core.conn.keysym_to_keycode({a_sym}))")
    assert a_codes
    mods = [m for kc in a_codes if (m := _qeval(manager, f"self.core.conn.get_modifier({kc})"))]
    assert mods == []


@pytest.mark.parametrize("manager", [GlobalModTapConfig], indirect=True)
def test_global_mod_tap(manager):
    # Tap executes on release
    _press(manager, Key([], "Control_L"))
    _release_pending(manager)
    assert _qeval(manager, "self.calls") == ["tap"]

    # Hold as modifier triggers modified binding; no tap on release
    _qexec(manager, "self.calls = []")
    _press(manager, Key([], "Control_L"))
    _press(manager, Key(["control"], "b"))
    assert _qeval(manager, "self.calls") == ["ctrl_b"]
    _release_pending(manager)
    assert _qeval(manager, "self.calls") == ["ctrl_b"]


@pytest.mark.parametrize("manager", [ChordModTapConfig], indirect=True)
def test_chord_leader_uses_global_mod_tap(manager):
    # Plain tap still executes when unused as modifier
    _press(manager, Key([], "Control_L"))
    _release_pending(manager)
    assert _qeval(manager, "self.calls") == ["tap"]

    # Holding control for the chord suppresses the tap and allows chord execution
    _qexec(manager, "self.calls = []")
    _press(manager, Key([], "Control_L"))
    _press(manager, Key(["control"], "space"))
    _release_pending(manager)
    _press(manager, Key([], "x"))
    assert _qeval(manager, "self.calls") == ["chord"]
    _release_pending(manager)
    assert _qeval(manager, "self.calls") == ["chord"]
