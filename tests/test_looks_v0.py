"""looks_v0 (#129): every row K1-K14, the second-look escalation, the hash and the file's validation. Pure: no
motion, no SDK, no render."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from reachy_ai.reasoner import contract as c
from reachy_ai.reasoner import looks as lk

CLEAR = {name: False for name in c.SUFFICIENCY_FLAGS}


def flags(*raised) -> c.Sufficiency:
    return c.Sufficiency(**{**CLEAR, **{name: True for name in raised}})


def facts(*, measured_at="IN", orientation="upright", missing=(), board_lost_under_arm=False,
          **causes) -> lk.LookFacts:
    return lk.LookFacts(measured_at=measured_at, orientation=orientation, missing=tuple(missing),
                        causes={flag: frozenset(codes) for flag, codes in causes.items()},
                        board_lost_under_arm=board_lost_under_arm)


@pytest.fixture(scope="module")
def looks():
    return lk.load_looks()


# (row, rule id, raised flags, facts, expected action)
CASES = [
    ("K1", "R2", ("stale",), facts(), "fresh"),
    ("K2", "R2", ("lens_unverified",), facts(), "fresh"),
    ("K3", "R2", ("blurred",), facts(), "close"),
    ("K4", "R2", ("occluded",), facts(occluded={"frame_edge"}), "close"),
    ("K4", "R2", ("occluded",), facts(occluded={"robot_body"}), "reframe"),
    ("K4b", "R2", ("depth_insufficient",),
     facts(measured_at=None, board_lost_under_arm=True, depth_insufficient={"no_outline_both_eyes"}), "reframe"),
    ("K4b", "R2", ("occluded", "depth_insufficient"),
     facts(board_lost_under_arm=True, occluded={"another_object"}), "reframe"),
    ("K5", "R2", ("occluded",), facts(occluded={"another_object"}), "none"),
    ("K5", "R2", ("occluded",), facts(occluded={"part_moved"}), "none"),
    ("K5", "R2", ("occluded",), facts(occluded={"no_solid_fits"}), "none"),
    ("K6", "R2", ("feature_not_visible",), facts(feature_not_visible={"top_face_out_of_picture"}), "close"),
    ("K6", "R2", ("feature_not_visible",),
     facts(orientation="lying", feature_not_visible={"orientation_not_upright"}), "none"),
    ("K7", "R2", ("depth_insufficient",), facts(measured_at="OUT", depth_insufficient={"out_only"}), "close"),
    ("K7", "R2", ("depth_insufficient",),
     facts(measured_at=None, depth_insufficient={"no_outline_both_eyes"}), "close"),
    ("K8", "R2", ("depth_insufficient",), facts(depth_insufficient={"dark_tape"}), "none"),
    ("K8", "R2", ("depth_insufficient",), facts(depth_insufficient={"height_bound"}), "none"),
    ("K9", "R6", (), facts(orientation="lying"), "none"),
    ("K9", "R6", (), facts(orientation="rotated"), "none"),
    ("K9", "R6", (), facts(orientation="unknown"), "close"),
    ("K10", "R10", (), facts(missing=("width",)), "close"),
    ("K11", "R3", (), facts(), "close"),
    ("K11", "R11", (), facts(), "close"),
    ("K12", "R7", (), facts(measured_at="IN"), "none"),
    ("K12", "R7", (), facts(measured_at="OUT"), "close"),
    ("K13", "R8", (), facts(), "close"),
    ("K14", "R5", (), facts(), "none"),
    ("K14", None, (), facts(), "none"),
]


@pytest.mark.parametrize("row, rule, raised, given, action", CASES)
def test_every_row_picks_its_look(looks, row, rule, raised, given, action):
    look = lk.choose_look(looks, rule, flags(*raised), given)
    assert (look.row, look.action) == (row, action)


def test_every_row_is_covered_by_a_case():
    assert {case[0] for case in CASES} == {f"K{n}" for n in range(1, 15)} | {"K4b"}


def test_a_lost_board_under_the_arm_reframes_and_otherwise_keeps_todays_row(looks):
    """E1 (owner, 2026-12-03): K4b, before K5; a lost board with no arm over it keeps K7, as before."""
    lost = dict(measured_at=None, depth_insufficient={"no_outline_both_eyes"})
    raised = flags("depth_insufficient")
    under = lk.choose_look(looks, "R2", raised, facts(board_lost_under_arm=True, **lost))
    assert (under.row, under.action) == ("K4b", "reframe")
    kept = lk.choose_look(looks, "R2", raised, facts(**lost))
    assert (kept.row, kept.action) == ("K7", "close")
    assert list(looks.rows).index("K4b") == list(looks.rows).index("K5") - 1


def test_k4b_comes_after_k1_to_k3_and_k4(looks):
    arm = dict(board_lost_under_arm=True)
    assert lk.choose_look(looks, "R2", flags("stale"), facts(**arm)).row == "K1"
    assert lk.choose_look(looks, "R2", flags("blurred"), facts(**arm)).row == "K3"
    assert lk.choose_look(looks, "R2", flags("occluded"), facts(occluded={"frame_edge"}, **arm)).row == "K4"
    assert lk.choose_look(looks, "R2", flags("occluded"), facts(occluded={"robot_body"}, **arm)).row == "K4"


def test_the_second_k4b_look_escalates_reframe_to_none(looks):
    args = ("R2", flags("depth_insufficient"), facts(board_lost_under_arm=True, measured_at=None))
    first = lk.choose_look(looks, *args)
    assert (first.row, first.action) == ("K4b", "reframe")
    assert lk.choose_look(looks, *args, previous=first).action == "none"


def test_the_first_matching_row_wins(looks):
    both = flags("stale", "blurred", "occluded")
    assert lk.choose_look(looks, "R2", both, facts(occluded={"frame_edge"})).row == "K1"
    assert lk.choose_look(looks, "R2", flags("blurred", "occluded"), facts(occluded={"frame_edge"})).row == "K3"
    # a lying part with the picture also cut short: K6 (none) comes before K7 (close)
    mixed = facts(measured_at="OUT", orientation="lying", feature_not_visible={"orientation_not_upright"},
                  depth_insufficient={"out_only"})
    assert lk.choose_look(looks, "R2", flags("feature_not_visible", "depth_insufficient"), mixed).row == "K6"


def test_an_occlusion_with_no_known_cause_takes_no_look(looks):
    assert lk.choose_look(looks, "R2", flags("occluded"), facts()).row == "K5"


def test_configurations_c_and_d_key_on_flags_and_the_observation_not_rule_ids(looks):
    assert lk.choose_look(looks, None, flags("blurred"), facts()).row == "K3"
    assert lk.choose_look(looks, None, flags(), facts(orientation="lying")).row == "K9"
    assert lk.choose_look(looks, None, flags(), facts(orientation="unknown", missing=("orientation",))).row == "K10"
    assert lk.choose_look(looks, None, flags(), facts(missing=("height",))).row == "K10"
    assert lk.choose_look(looks, None, flags(), facts()).row == "K14"


def test_the_second_look_escalates_close_to_reframe_then_none(looks):
    args = ("R2", flags("blurred"), facts())
    first = lk.choose_look(looks, *args)
    assert first.action == "close"
    second = lk.choose_look(looks, *args, previous=first)
    assert (second.row, second.action) == ("K3", "reframe")
    third = lk.choose_look(looks, *args, previous=second)
    assert (third.row, third.action) == ("K3", "none")


def test_no_escalation_when_another_row_fires_or_the_last_look_was_not_close(looks):
    blurred = lk.choose_look(looks, "R2", flags("blurred"), facts())
    other = lk.choose_look(looks, "R3", flags(), facts(), previous=blurred)
    assert (other.row, other.action) == ("K11", "close")
    fresh = lk.choose_look(looks, "R2", flags("stale"), facts())
    again = lk.choose_look(looks, "R2", flags("stale"), facts(), previous=fresh)
    assert again.action == "fresh"
    none = lk.choose_look(looks, "R5", flags(), facts())
    assert lk.choose_look(looks, "R5", flags(), facts(), previous=none).action == "none"


def test_the_table_hash_is_the_files_sha256(looks):
    raw = (lk.LOOKS_DIR / lk.LOOKS_FILE).read_bytes()
    assert looks.sha256 == hashlib.sha256(raw).hexdigest() and looks.version == "looks_v0"


def test_facts_come_from_the_analysers_details():
    details = {"measured_at": "OUT", "causes": {"occluded": [{"code": "frame_edge", "text": "x"}],
                                                 "depth_insufficient": [{"code": "out_only", "text": "y"}]}}
    given = lk.facts_from_details(details, orientation="upright", missing=("hole",))
    assert given == facts(measured_at="OUT", missing=("hole",), occluded={"frame_edge"},
                          depth_insufficient={"out_only"})
    assert not given.board_lost_under_arm
    under = lk.facts_from_details({**details, "board_arm": {"state": "board_lost_arm_covers"}}, orientation="upright")
    assert under.board_lost_under_arm
    for state in ("board_found", "board_lost", "unknown", "not_assessed"):
        assert not lk.facts_from_details({**details, "board_arm": {"state": state}},
                                         orientation="upright").board_lost_under_arm


def write(tmp_path: Path, text: str) -> Path:
    (tmp_path / lk.LOOKS_FILE).write_text(text)
    return tmp_path


def mutate(old: str, new: str) -> str:
    text = (lk.LOOKS_DIR / lk.LOOKS_FILE).read_text()
    assert old in text
    return text.replace(old, new, 1)


@pytest.mark.parametrize("old, new", [
    ("{default: fresh}", "{default: teleport}"),                       # unknown action
    ("{frame_edge: close, robot_body: reframe}", "{frame_edge: close}"),  # a variant is missing
    ("  - id: K4b\n", "  - id: K4c\n"),                                  # an unknown row
    ("{default: none}\n  - id: K6", "{default: none, extra: none}\n  - id: K6"),  # an unknown variant
    ("id: K14", "id: K13"),                                            # a row twice
    ("escalation: {close: reframe, reframe: none}", "escalation: {close: reframe}"),
    ("version: looks_v0", "version: looks_v1"),
    ("version: looks_v0", "version: looks_v0\nversion: looks_v0"),     # a duplicate key
    ("frozen: false", "frozen: false\nsurprise: 1"),
])
def test_a_bad_table_is_refused(tmp_path, old, new):
    with pytest.raises(lk.LooksError):
        lk.load_looks(write(tmp_path, mutate(old, new)))


def test_the_module_commands_nothing():
    source = Path(lk.__file__).read_text()
    for word in ("reachy_sdk", "reachy2_sdk", "primitives", "safety", "ReachyClient"):
        assert word not in source
