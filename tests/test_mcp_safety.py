import shlex

import pytest

pytest.importorskip("mcp")

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

from soco_cli.mcp_safety import (  # noqa: E402
    check_action,
    check_command_line,
    refused_actions,
    split_segments,
)


def test_alias_refused_like_canonical():
    assert refused_actions(["Kitchen", "cq"]) == ["clear_queue"]
    assert refused_actions(["Kitchen", "remove_favorite", "Jazz"]) == [
        "remove_favourite"
    ]


def test_case_insensitive():
    assert refused_actions(["Kitchen", "CQ"]) == ["clear_queue"]


def test_with_args_only_refused_when_setting():
    assert refused_actions(["Kitchen", "status_light"]) == []
    assert refused_actions(["Kitchen", "status_light", "off"]) == ["status_light"]


def test_sequence_segments_scanned():
    toks = shlex.split('"Test\'s Room" volume 20 : wait 5s : Kitchen clear_queue')
    assert refused_actions(toks) == ["clear_queue"]


def test_harmless_sequence_allowed():
    assert (
        refused_actions(shlex.split("Kitchen play_fav Jazz : Kitchen sleep 30m")) == []
    )


def test_split_segments():
    assert split_segments(["a", "b", ":", "c"]) == [["a", "b"], ["c"]]


def test_speaker_named_like_an_action_cannot_hide_destructive_action():
    assert refused_actions(["stop", "cq"]) == ["clear_queue"]


def test_check_action():
    with pytest.raises(ToolError, match="--allow-destructive"):
        check_action("cq", [], False)
    check_action("cq", [], True)
    check_action("status_light", [], False)
    with pytest.raises(ToolError):
        check_action("status_light", ["off"], False)


def test_check_command_line_refuses_leading_options_even_when_allowed():
    for allow in (False, True):
        with pytest.raises(ToolError, match="options"):
            check_command_line(["-l", "Kitchen", "cq"], allow)
    check_command_line(["Kitchen", "volume", "-5"], False)


def test_check_command_line_refuses_destructive():
    with pytest.raises(ToolError, match="clear_queue"):
        check_command_line(["Kitchen", "pause", ":", "Kitchen", "cq"], False)
    check_command_line(["Kitchen", "cq"], True)


@pytest.mark.parametrize(
    "cond",
    [
        "if_playing",
        "if_stopped",
        "if_queue",
        "if_no_queue",
        "if_coordinator",
        "if_not_coordinator",
        "if_muted",
        "if_not_muted",
    ],
)
def test_conditional_does_not_hide_destructive_action(cond):
    assert refused_actions(["Kitchen", cond, "cq"]) == ["clear_queue"]
    assert refused_actions(["Kitchen", cond.upper(), "CQ"]) == ["clear_queue"]
    assert refused_actions([cond, "cq"]) == ["clear_queue"]
    with pytest.raises(ToolError):
        check_action(cond, ["cq"], False)
    with pytest.raises(ToolError):
        check_command_line(["Kitchen", cond, "cq"], False)


def test_nested_conditionals_followed():
    assert refused_actions(["Kitchen", "if_stopped", "if_queue", "clear_queue"]) == [
        "clear_queue"
    ]
    assert refused_actions(
        ["K", "if_playing", "if_stopped", "if_no_queue", "if_coordinator", "cq"]
    ) == ["clear_queue"]


def test_conditional_with_args_rule_applies_to_final_action():
    assert refused_actions(["Kitchen", "if_playing", "status_light", "off"]) == [
        "status_light"
    ]
    assert refused_actions(["Kitchen", "if_playing", "status_light"]) == []
    assert refused_actions(["Kitchen", "if_playing", "volume", "20"]) == []
    check_action("if_playing", ["status_light"], False)
    with pytest.raises(ToolError):
        check_action("if_playing", ["status_light", "off"], False)
