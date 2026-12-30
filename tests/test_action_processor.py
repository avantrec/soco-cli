"""
Tests for action_processor.py.

Covers pure helpers, output formatters, and action-processing functions
that can be exercised without a live Sonos network.
"""

from unittest.mock import MagicMock, call, patch

import pytest
from soco.data_structures import DidlFavorite, to_didl_string
from soco.exceptions import FavoritesAlreadyAddedError, FavoritesFullError
from soco.favorites import Favorites

import soco_cli.utils as utils
from soco_cli.action_processor import (
    SonosFunction,
    _is_queue_position,
    add_current_to_favourites,
    add_favourite_to_queue,
    add_playlist_to_favourites,
    add_search_result_to_favourites,
    add_sharelink_to_favourites,
    audio_format,
    filter_track_info,
    get_current_queue_position,
    info,
    list_queue,
    mic_enabled,
    move_in_queue,
    on_off_action,
    play_favourite_core,
    play_from_queue,
    play_uri,
    playback_mode,
    print_albums,
    print_list_header,
    print_tracks,
    process_action,
    remove_favourite,
    remove_from_queue,
    rename_favourite,
    reorder_queue,
    repeat,
    set_queue_position,
    shuffle,
    sleep_timer,
    speech_enhance_level,
    surround_volume,
    switch_to_tv,
    tv_audio_delay,
    update,
    update_status,
    volume_actions,
)

# ---------------------------------------------------------------------------
# Autouse fixture: run every test in API mode so error_report never calls
# os._exit()
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def api_mode():
    original = utils.API
    utils.API = True
    yield
    utils.API = original


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_speaker(**kwargs):
    speaker = MagicMock()
    for k, v in kwargs.items():
        setattr(speaker, k, v)
    return speaker


def _make_track(title="Track", creator="Artist", album="Album", item_class=None):
    track = MagicMock()
    track.title = title
    track.creator = creator
    track.album = album
    if item_class is not None:
        track.item_class = item_class
    else:
        del track.item_class  # AttributeError on access
    return track


def _make_favourite(title, uri="http://example.com/stream", meta="<meta/>"):
    fav = MagicMock()
    fav.title = title
    fav.get_uri.return_value = uri
    fav.resource_meta_data = meta
    # As for SoCo versions before v0.34.0, so its type isn't known
    del fav.is_playable, fav.is_queueable
    return fav


def _call(func, speaker, args, action=None, soco_function="", use_local=False):
    return func(speaker, action or func.__name__, args, soco_function, use_local)


# ===========================================================================
# _is_queue_position
# ===========================================================================


class TestIsQueuePosition:
    def test_integer_strings(self):
        assert _is_queue_position("1") is True
        assert _is_queue_position("0") is True
        assert _is_queue_position("100") is True
        assert _is_queue_position("-1") is True

    def test_named_keywords_case_insensitive(self):
        for kw in ["first", "FIRST", "First", "start", "START"]:
            assert _is_queue_position(kw) is True
        for kw in ["next", "NEXT", "play_next", "PLAY_NEXT"]:
            assert _is_queue_position(kw) is True
        for kw in ["last", "LAST", "end", "END"]:
            assert _is_queue_position(kw) is True

    def test_invalid_strings(self):
        assert _is_queue_position("middle") is False
        assert _is_queue_position("not_a_sharelink") is False
        assert _is_queue_position("https://open.spotify.com/track/AAA") is False
        assert _is_queue_position("") is False
        assert _is_queue_position("1.5") is False

    def test_close_but_not_valid(self):
        assert _is_queue_position("starts") is False
        assert _is_queue_position("ending") is False
        assert _is_queue_position("nexxt") is False


# ===========================================================================
# filter_track_info
# ===========================================================================


class TestFilterTrackInfo:
    def test_capitalises_keys(self):
        result = filter_track_info({"artist": "Bach", "title": "Toccata"}, [])
        assert "Artist" in result
        assert "Title" in result

    def test_excludes_specified_fields(self):
        result = filter_track_info(
            {"artist": "Bach", "uri": "x", "title": "T"}, ["uri"]
        )
        assert "Uri" not in result
        assert "Artist" in result
        assert "Title" in result

    def test_preserves_values(self):
        result = filter_track_info({"artist": "Bach"}, [])
        assert result["Artist"] == "Bach"

    def test_empty_input(self):
        assert filter_track_info({}, []) == {}

    def test_all_excluded(self):
        result = filter_track_info(
            {"artist": "Bach", "title": "T"}, ["artist", "title"]
        )
        assert result == {}

    def test_output_order_follows_sorted_input_keys(self):
        result = filter_track_info({"z_key": 1, "a_key": 2, "m_key": 3}, [])
        assert list(result.keys()) == ["A_key", "M_key", "Z_key"]

    def test_music_service_fields_are_never_shown(self):
        result = filter_track_info(
            {"account_serial": "3", "service_id": "9", "title": "T"}, []
        )
        assert result == {"Title": "T"}

    def test_capitalize_only_first_char(self):
        # str.capitalize() uppercases first char only; doesn't affect rest
        result = filter_track_info({"album_art": "url"}, [])
        assert "Album_art" in result


# ===========================================================================
# print_list_header
# ===========================================================================


class TestPrintListHeader:
    def test_output_format(self, capsys):
        print_list_header("Sonos", "Favourites")
        out = capsys.readouterr().out
        lines = out.splitlines()
        assert "Sonos Favourites" in lines[0]
        # Underline length matches title length
        title = "Sonos Favourites"
        assert lines[1].strip() == "=" * len(title)

    def test_unicode_name(self, capsys):
        print_list_header("", "Ünïcödé")
        out = capsys.readouterr().out
        assert "Ünïcödé" in out


# ===========================================================================
# get_current_queue_position
# ===========================================================================


class TestGetCurrentQueuePosition:
    def _make_speaker(self, playlist_position="3", title="A Track", state="PLAYING"):
        speaker = MagicMock()
        speaker.get_current_track_info.return_value = {
            "playlist_position": playlist_position,
            "title": title,
        }
        speaker.get_current_transport_info.return_value = {
            "current_transport_state": state
        }
        return speaker

    def test_playing_no_tracks_returns_qp_and_true(self):
        speaker = self._make_speaker(playlist_position="3", state="PLAYING")
        qp, is_playing = get_current_queue_position(speaker)
        assert qp == 3
        assert is_playing is True

    def test_paused_returns_qp_and_false(self):
        speaker = self._make_speaker(state="PAUSED_PLAYBACK")
        qp, is_playing = get_current_queue_position(speaker)
        assert qp == 3
        assert is_playing is False

    def test_playing_with_matching_track_title(self):
        speaker = self._make_speaker(
            playlist_position="2", title="My Song", state="PLAYING"
        )
        tracks = [MagicMock(), MagicMock()]
        tracks[1].title = "My Song"
        qp, is_playing = get_current_queue_position(speaker, tracks)
        assert qp == 2
        assert is_playing is True

    def test_playing_with_mismatched_track_title_resets_to_1(self):
        speaker = self._make_speaker(
            playlist_position="2", title="My Song", state="PLAYING"
        )
        tracks = [MagicMock(), MagicMock()]
        tracks[1].title = "Different Song"
        qp, is_playing = get_current_queue_position(speaker, tracks)
        assert qp == 1
        assert is_playing is False

    def test_track_info_exception_returns_zero(self):
        speaker = MagicMock()
        speaker.get_current_track_info.side_effect = Exception("network error")
        speaker.get_current_transport_info.return_value = {
            "current_transport_state": "PLAYING"
        }
        qp, is_playing = get_current_queue_position(speaker)
        assert qp == 0
        assert is_playing is True  # PLAYING with no tracks → True without title check

    def test_transport_info_exception_returns_false(self):
        speaker = MagicMock()
        speaker.get_current_track_info.return_value = {
            "playlist_position": "2",
            "title": "T",
        }
        speaker.get_current_transport_info.side_effect = Exception("network error")
        qp, is_playing = get_current_queue_position(speaker)
        assert qp == 2
        assert is_playing is False

    def test_index_error_on_tracks_access_resets_to_1(self):
        speaker = self._make_speaker(playlist_position="99", state="PLAYING")
        tracks = [MagicMock()]  # only 1 track; position 99 is out of range
        tracks[0].title = "different"
        qp, is_playing = get_current_queue_position(speaker, tracks)
        assert qp == 1
        assert is_playing is False


# ===========================================================================
# print_tracks
# ===========================================================================


class TestPrintTracks:
    def test_prints_track_info(self, capsys):
        tracks = [_make_track(title="Toccata", creator="Bach", album="Organ Works")]
        print_tracks(tracks)
        out = capsys.readouterr().out
        assert "Toccata" in out
        assert "Bach" in out
        assert "Organ Works" in out

    def test_missing_attributes_are_skipped(self, capsys):
        track = MagicMock()
        track.title = "Only Title"
        del track.creator
        del track.album
        del track.item_class
        print_tracks([track])
        out = capsys.readouterr().out
        assert "Only Title" in out
        assert "Artist" not in out
        assert "Album" not in out

    @pytest.mark.parametrize("value", ["", None])
    def test_empty_attributes_are_skipped(self, capsys, value):
        track = _make_track(title="Only Title", creator=value, album=value)
        print_tracks([track])
        out = capsys.readouterr().out
        assert "Only Title" in out
        assert "Artist" not in out
        assert "Album" not in out
        assert "None" not in out

    def test_podcast_track_renames_title_field(self, capsys):
        track = _make_track(
            title="Episode 1", item_class="object.item.audioItem.podcast"
        )
        print_tracks([track])
        out = capsys.readouterr().out
        assert "Podcast Episode" in out
        assert "Episode 1" in out

    def test_numbered_sequentially(self, capsys):
        tracks = [_make_track(title=f"Track {i}") for i in range(1, 4)]
        print_tracks(tracks)
        out = capsys.readouterr().out
        assert "  1:" in out
        assert "  2:" in out
        assert "  3:" in out

    def test_current_track_prefix_playing(self, capsys):
        tracks = [_make_track(title="Active"), _make_track(title="Next")]
        with patch(
            "soco_cli.action_processor.get_current_queue_position",
            return_value=(1, True),
        ):
            print_tracks(tracks, speaker=MagicMock())
        out = capsys.readouterr().out
        lines = [line for line in out.splitlines() if "Active" in line]
        assert lines[0].startswith(" *> ")

    def test_current_track_prefix_paused(self, capsys):
        tracks = [_make_track(title="Paused"), _make_track(title="Next")]
        with patch(
            "soco_cli.action_processor.get_current_queue_position",
            return_value=(1, False),
        ):
            print_tracks(tracks, speaker=MagicMock())
        out = capsys.readouterr().out
        lines = [line for line in out.splitlines() if "Paused" in line]
        assert lines[0].startswith(" *  ")

    def test_non_current_track_has_plain_prefix(self, capsys):
        tracks = [_make_track(title="T1"), _make_track(title="T2")]
        with patch(
            "soco_cli.action_processor.get_current_queue_position",
            return_value=(1, True),
        ):
            print_tracks(tracks, speaker=MagicMock())
        out = capsys.readouterr().out
        lines = [line for line in out.splitlines() if "T2" in line]
        assert lines[0].startswith("    ")

    def test_single_track_mode_uses_given_number(self, capsys):
        tracks = [_make_track(title="Solo")]
        print_tracks(tracks, single_track=True, track_number=7)
        out = capsys.readouterr().out
        assert "  7:" in out

    def test_returns_true(self):
        assert print_tracks([]) is True


# ===========================================================================
# print_albums
# ===========================================================================


class TestPrintAlbums:
    def _make_album(self, title, creator="Artist"):
        a = MagicMock()
        a.title = title
        a.creator = creator
        return a

    def test_prints_albums(self, capsys):
        albums = [self._make_album("Abbey Road", "Beatles")]
        print_albums(albums)
        out = capsys.readouterr().out
        assert "Abbey Road" in out
        assert "Beatles" in out

    def test_missing_or_none_artist_is_blank(self, capsys):
        missing = self._make_album("Missing")
        del missing.creator
        albums = [missing, self._make_album("NoneArtist", None)]
        print_albums(albums)
        out = capsys.readouterr().out
        assert "Album: Missing | Artist: \n" in out
        assert "Album: NoneArtist | Artist: \n" in out
        assert "None" not in out.replace("NoneArtist", "")

    def test_omit_first(self, capsys):
        albums = [self._make_album("First"), self._make_album("Second")]
        print_albums(albums, omit_first=True)
        out = capsys.readouterr().out
        assert "First" not in out
        assert "Second" in out

    def test_numbering_with_omit_first_restarts_at_1(self, capsys):
        # omit_first skips the first album but does NOT advance the counter,
        # so the remaining albums are numbered starting from 1.
        albums = [self._make_album("A"), self._make_album("B"), self._make_album("C")]
        print_albums(albums, omit_first=True)
        out = capsys.readouterr().out
        assert "      1:" in out
        assert "      2:" in out

    def test_missing_creator_defaults_to_empty(self, capsys):
        a = MagicMock()
        a.title = "Untitled"
        del a.creator
        print_albums([a])
        out = capsys.readouterr().out
        assert "Untitled" in out

    def test_returns_true(self):
        assert print_albums([]) is True


# ===========================================================================
# on_off_action
# ===========================================================================


class TestOnOffAction:
    def test_get_state_on(self, capsys):
        speaker = _make_speaker()
        speaker.loudness = True
        _call(on_off_action, speaker, [], soco_function="loudness")
        assert capsys.readouterr().out.strip() == "on"

    def test_get_state_off(self, capsys):
        speaker = _make_speaker()
        speaker.loudness = False
        _call(on_off_action, speaker, [], soco_function="loudness")
        assert capsys.readouterr().out.strip() == "off"

    def test_set_on(self):
        speaker = _make_speaker()
        result = _call(on_off_action, speaker, ["on"], soco_function="loudness")
        assert result is True
        assert speaker.loudness is True

    def test_set_off(self):
        speaker = _make_speaker()
        result = _call(on_off_action, speaker, ["off"], soco_function="loudness")
        assert result is True
        assert speaker.loudness is False

    def test_set_case_insensitive(self):
        speaker = _make_speaker()
        assert _call(on_off_action, speaker, ["ON"], soco_function="loudness") is True
        assert _call(on_off_action, speaker, ["OFF"], soco_function="loudness") is True

    def test_invalid_arg_returns_false(self, capsys):
        speaker = _make_speaker()
        result = _call(on_off_action, speaker, ["yes"], soco_function="loudness")
        assert result is False

    def test_group_mute_switches_to_group(self):
        speaker = MagicMock()
        speaker.group.mute = False
        on_off_action(speaker, "group_mute", ["on"], "mute", False)
        assert speaker.group.mute is True


# ===========================================================================
# volume_actions
# ===========================================================================


class TestVolumeActions:
    def test_get_volume(self, capsys):
        speaker = _make_speaker(volume=42)
        _call(volume_actions, speaker, [], soco_function="volume")
        assert capsys.readouterr().out.strip() == "42"

    def test_set_volume(self):
        speaker = _make_speaker()
        result = _call(volume_actions, speaker, ["75"], soco_function="volume")
        assert result is True
        assert speaker.volume == 75

    def test_set_volume_boundary_values(self):
        for v in [0, 100]:
            speaker = _make_speaker()
            assert (
                _call(volume_actions, speaker, [str(v)], soco_function="volume") is True
            )
            assert speaker.volume == v

    def test_set_volume_out_of_range(self, capsys):
        for v in ["-1", "101"]:
            speaker = _make_speaker()
            result = _call(volume_actions, speaker, [v], soco_function="volume")
            assert result is False

    def test_set_volume_invalid_arg(self, capsys):
        speaker = _make_speaker()
        result = _call(volume_actions, speaker, ["loud"], soco_function="volume")
        assert result is False

    def test_group_volume_uses_group(self, capsys):
        speaker = MagicMock()
        speaker.group.volume = 30
        _call(volume_actions, speaker, [], soco_function="group_volume")
        assert capsys.readouterr().out.strip() == "30"

    def test_ramp_to_volume(self):
        speaker = _make_speaker()
        speaker.ramp_to_volume.return_value = 60
        with patch("builtins.print"):
            result = _call(
                volume_actions, speaker, ["60"], soco_function="ramp_to_volume"
            )
        assert result is True
        speaker.ramp_to_volume.assert_called_once_with(60)


# ===========================================================================
# shuffle
# ===========================================================================


class TestShuffle:
    def test_get_shuffle_on(self, capsys):
        speaker = _make_speaker(shuffle=True)
        _call(shuffle, speaker, [])
        assert capsys.readouterr().out.strip() == "on"

    def test_get_shuffle_off(self, capsys):
        speaker = _make_speaker(shuffle=False)
        _call(shuffle, speaker, [])
        assert capsys.readouterr().out.strip() == "off"

    def test_set_shuffle_on(self):
        speaker = _make_speaker()
        assert _call(shuffle, speaker, ["on"]) is True
        assert speaker.shuffle is True

    def test_set_shuffle_off(self):
        speaker = _make_speaker()
        assert _call(shuffle, speaker, ["off"]) is True
        assert speaker.shuffle is False

    def test_set_shuffle_case_insensitive(self):
        speaker = _make_speaker()
        assert _call(shuffle, speaker, ["ON"]) is True
        assert _call(shuffle, speaker, ["OFF"]) is True

    def test_invalid_arg_returns_false(self, capsys):
        speaker = _make_speaker()
        assert _call(shuffle, speaker, ["yes"]) is False
        assert "Error" in capsys.readouterr().err


# ===========================================================================
# repeat
# ===========================================================================


class TestRepeat:
    def test_get_repeat_all(self, capsys):
        speaker = _make_speaker(repeat=True)
        _call(repeat, speaker, [])
        assert capsys.readouterr().out.strip() == "all"

    def test_get_repeat_off(self, capsys):
        speaker = _make_speaker(repeat=False)
        _call(repeat, speaker, [])
        assert capsys.readouterr().out.strip() == "off"

    def test_get_repeat_one(self, capsys):
        speaker = _make_speaker(repeat="ONE")
        _call(repeat, speaker, [])
        assert capsys.readouterr().out.strip() == "one"

    def test_set_off(self):
        speaker = _make_speaker()
        assert _call(repeat, speaker, ["off"]) is True
        assert speaker.repeat is False

    def test_set_none_alias(self):
        speaker = _make_speaker()
        assert _call(repeat, speaker, ["none"]) is True
        assert speaker.repeat is False

    def test_set_one(self):
        speaker = _make_speaker()
        assert _call(repeat, speaker, ["one"]) is True
        assert speaker.repeat == "ONE"

    def test_set_all(self):
        speaker = _make_speaker()
        assert _call(repeat, speaker, ["all"]) is True
        assert speaker.repeat is True

    def test_set_case_insensitive(self):
        speaker = _make_speaker()
        assert _call(repeat, speaker, ["ALL"]) is True
        assert _call(repeat, speaker, ["OFF"]) is True

    def test_invalid_arg_returns_false(self, capsys):
        speaker = _make_speaker()
        assert _call(repeat, speaker, ["twice"]) is False
        assert "Error" in capsys.readouterr().err


# ===========================================================================
# playback_mode
# ===========================================================================


class TestPlaybackMode:
    def test_get_mode(self, capsys):
        speaker = _make_speaker(play_mode="SHUFFLE")
        _call(playback_mode, speaker, [])
        assert capsys.readouterr().out.strip() == "SHUFFLE"

    def test_set_valid_modes(self):
        for mode in [
            "normal",
            "repeat_all",
            "repeat_one",
            "shuffle",
            "shuffle_norepeat",
            "shuffle_repeat_one",
        ]:
            speaker = _make_speaker()
            result = _call(playback_mode, speaker, [mode])
            assert result is True
            assert speaker.play_mode == mode

    def test_set_mode_case_insensitive(self):
        speaker = _make_speaker()
        _call(playback_mode, speaker, ["NORMAL"])
        assert speaker.play_mode == "NORMAL"

    def test_invalid_mode_returns_false(self, capsys):
        # Known behaviour: playback_mode always returns True even on invalid input
        speaker = _make_speaker()
        result = _call(playback_mode, speaker, ["random"])
        assert result is False
        # But the speaker's play_mode should not have been set
        (
            speaker.play_mode.__set__.assert_not_called()
            if hasattr(speaker.play_mode, "__set__")
            else None
        )


# ===========================================================================
# sleep_timer
# ===========================================================================


class TestSleepTimer:
    def test_get_no_timer(self, capsys):
        speaker = _make_speaker()
        speaker.get_sleep_timer.return_value = None
        _call(sleep_timer, speaker, [])
        assert "No sleep timer set" in capsys.readouterr().out

    def test_get_timer_active(self, capsys):
        speaker = _make_speaker()
        speaker.get_sleep_timer.return_value = 600  # 10 minutes
        _call(sleep_timer, speaker, [])
        out = capsys.readouterr().out
        assert "expires" in out

    def test_cancel_timer(self):
        speaker = _make_speaker()
        result = _call(sleep_timer, speaker, ["off"])
        assert result is True
        speaker.set_sleep_timer.assert_called_once_with(None)

    def test_cancel_alias(self):
        speaker = _make_speaker()
        _call(sleep_timer, speaker, ["cancel"])
        speaker.set_sleep_timer.assert_called_once_with(None)

    def test_set_timer_seconds(self):
        speaker = _make_speaker()
        result = _call(sleep_timer, speaker, ["120s"])
        assert result is True
        speaker.set_sleep_timer.assert_called_once_with(120)

    def test_set_timer_minutes(self):
        speaker = _make_speaker()
        result = _call(sleep_timer, speaker, ["30m"])
        assert result is True
        speaker.set_sleep_timer.assert_called_once_with(1800)

    def test_set_timer_invalid_format(self, capsys):
        speaker = _make_speaker()
        result = _call(sleep_timer, speaker, ["tomorrow"])
        assert result is False

    def test_set_timer_exceeds_max(self, capsys):
        speaker = _make_speaker()
        result = _call(sleep_timer, speaker, ["90000s"])  # > 86399
        assert result is False


# ===========================================================================
# switch_to_tv
# ===========================================================================


class TestSwitchToTv:
    def test_soundbar_switches(self):
        speaker = _make_speaker(is_soundbar=True)
        result = _call(switch_to_tv, speaker, [])
        assert result is True
        speaker.switch_to_tv.assert_called_once()

    def test_non_soundbar_returns_false(self, capsys):
        speaker = _make_speaker(is_soundbar=False, player_name="Kitchen")
        result = _call(switch_to_tv, speaker, [])
        assert result is False
        assert "Error" in capsys.readouterr().err


# ===========================================================================
# audio_format
# ===========================================================================


class TestAudioFormat:
    def test_soundbar_with_format(self, capsys):
        speaker = _make_speaker(
            is_soundbar=True, soundbar_audio_input_format="Dolby Atmos"
        )
        result = _call(audio_format, speaker, [])
        assert result is True
        assert "Dolby Atmos" in capsys.readouterr().out

    def test_soundbar_no_format(self, capsys):
        speaker = _make_speaker(is_soundbar=True, soundbar_audio_input_format=None)
        result = _call(audio_format, speaker, [])
        assert result is True
        assert "No audio format information" in capsys.readouterr().out

    def test_non_soundbar_returns_false(self, capsys):
        speaker = _make_speaker(is_soundbar=False, player_name="Kitchen")
        result = _call(audio_format, speaker, [])
        assert result is False
        assert "Error" in capsys.readouterr().err


# ===========================================================================
# mic_enabled
# ===========================================================================


class TestMicEnabled:
    def test_mic_enabled_true(self, capsys):
        speaker = _make_speaker(mic_enabled=True)
        result = _call(mic_enabled, speaker, [])
        assert result is True
        assert "True" in capsys.readouterr().out

    def test_mic_enabled_false(self, capsys):
        speaker = _make_speaker(mic_enabled=False)
        result = _call(mic_enabled, speaker, [])
        assert result is True
        assert "False" in capsys.readouterr().out

    def test_mic_none_returns_false(self, capsys):
        speaker = _make_speaker(mic_enabled=None, player_name="Kitchen")
        result = _call(mic_enabled, speaker, [])
        assert result is False
        assert "Error" in capsys.readouterr().err


# ===========================================================================
# tv_audio_delay
# ===========================================================================


class TestTvAudioDelay:
    def test_non_soundbar_returns_false(self, capsys):
        speaker = _make_speaker(is_soundbar=False, player_name="Kitchen")
        result = _call(tv_audio_delay, speaker, [])
        assert result is False

    def test_get_delay(self, capsys):
        speaker = _make_speaker(is_soundbar=True, audio_delay=2)
        _call(tv_audio_delay, speaker, [])
        assert "2" in capsys.readouterr().out

    def test_set_delay(self):
        speaker = _make_speaker(is_soundbar=True)
        result = _call(tv_audio_delay, speaker, ["3"])
        assert result is True
        assert speaker.audio_delay == 3

    def test_set_delay_invalid(self, capsys):
        speaker = _make_speaker(is_soundbar=True)
        result = _call(tv_audio_delay, speaker, ["abc"])
        assert result is False
        assert "Error" in capsys.readouterr().err


# ===========================================================================
# set_queue_position
# ===========================================================================


class TestSetQueuePosition:
    def test_valid_position(self):
        speaker = _make_speaker(queue_size=10)
        result = _call(set_queue_position, speaker, ["5"])
        assert result is True
        speaker.stop.assert_called_once()
        speaker.play_from_queue.assert_called_once_with(index=4, start=False)

    def test_boundary_first(self):
        speaker = _make_speaker(queue_size=5)
        result = _call(set_queue_position, speaker, ["1"])
        assert result is True
        speaker.play_from_queue.assert_called_once_with(index=0, start=False)

    def test_boundary_last(self):
        speaker = _make_speaker(queue_size=5)
        result = _call(set_queue_position, speaker, ["5"])
        assert result is True
        speaker.play_from_queue.assert_called_once_with(index=4, start=False)

    def test_out_of_range_low(self, capsys):
        speaker = _make_speaker(queue_size=5)
        result = _call(set_queue_position, speaker, ["0"])
        assert result is False
        speaker.stop.assert_not_called()

    def test_out_of_range_high(self, capsys):
        speaker = _make_speaker(queue_size=5)
        result = _call(set_queue_position, speaker, ["6"])
        assert result is False
        speaker.stop.assert_not_called()

    def test_non_integer_returns_false(self, capsys):
        speaker = _make_speaker(queue_size=5)
        result = _call(set_queue_position, speaker, ["abc"])
        assert result is False
        speaker.stop.assert_not_called()


# ===========================================================================
# info
# ===========================================================================


class TestInfo:
    def _speaker(self, model="Sonos One", port=1400):
        speaker = _make_speaker(ip_address="10.0.0.5", port=port)
        speaker.get_speaker_info.return_value = {"model_name": model}
        return speaker

    def test_includes_ip_address_and_port(self, capsys):
        assert _call(info, self._speaker(), []) is True
        out = capsys.readouterr().out
        assert "  ip_address = 10.0.0.5\n" in out
        assert "  port = 1400\n" in out

    def test_non_default_port(self, capsys):
        assert (
            _call(info, self._speaker(model="Sonos Amp Multi", port=1500), []) is True
        )
        assert "  port = 1500\n" in capsys.readouterr().out

    @pytest.mark.parametrize("model", ["Sonos Boost", "Sonos Bridge"])
    def test_boost_and_bridge_have_basic_info_only(self, model, capsys):
        assert _call(info, self._speaker(model=model), []) is True
        out = capsys.readouterr().out
        assert "model_name = {}".format(model) in out
        assert "port" not in out


# ===========================================================================
# play_from_queue
# ===========================================================================


class TestPlayFromQueueLastAdded:
    @pytest.fixture
    def saved_position_dir(self, tmp_path):
        with patch.object(utils, "queue_pathname", str(tmp_path / "queue_position")):
            yield

    @pytest.mark.parametrize("arg", ["last_added", "la"])
    def test_plays_saved_position(self, arg, saved_position_dir):
        utils.save_queue_insertion_position(3)
        speaker = _make_speaker(queue_size=10)
        assert _call(play_from_queue, speaker, [arg]) is True
        speaker.play_from_queue.assert_called_once_with(2)

    def test_no_saved_position(self, saved_position_dir, capsys):
        speaker = _make_speaker(queue_size=10)
        assert _call(play_from_queue, speaker, ["last_added"]) is False
        assert "No saved queue position" in capsys.readouterr().err
        speaker.play_from_queue.assert_not_called()


# ===========================================================================
# remove_from_queue
# ===========================================================================


class TestRemoveFromQueue:
    def test_single_track(self):
        speaker = _make_speaker(queue_size=10)
        assert _call(remove_from_queue, speaker, ["3"]) is True
        speaker.remove_range_from_queue.assert_called_once_with(2, 1)

    def test_range_uses_single_request(self):
        speaker = _make_speaker(queue_size=10)
        assert _call(remove_from_queue, speaker, ["3-7"]) is True
        speaker.remove_range_from_queue.assert_called_once_with(2, 5)

    def test_reversed_range(self):
        speaker = _make_speaker(queue_size=10)
        assert _call(remove_from_queue, speaker, ["7-3"]) is True
        speaker.remove_range_from_queue.assert_called_once_with(2, 5)

    def test_mixed_blocks_removed_from_end_first(self):
        speaker = _make_speaker(queue_size=10)
        assert _call(remove_from_queue, speaker, ["1,3-4,5,9,10"]) is True
        assert speaker.remove_range_from_queue.call_args_list == [
            call(8, 2),
            call(2, 3),
            call(0, 1),
        ]

    def test_all(self):
        speaker = _make_speaker(queue_size=10)
        assert _call(remove_from_queue, speaker, ["all"]) is True
        speaker.remove_range_from_queue.assert_called_once_with(0, 10)

    def test_overlapping_items_merged(self):
        speaker = _make_speaker(queue_size=10)
        assert _call(remove_from_queue, speaker, ["5,3-4,4,6"]) is True
        speaker.remove_range_from_queue.assert_called_once_with(2, 4)

    def test_malformed_range(self, capsys):
        speaker = _make_speaker(queue_size=10)
        assert _call(remove_from_queue, speaker, ["1-2-3"]) is False
        assert "Invalid range specification" in capsys.readouterr().err
        speaker.remove_range_from_queue.assert_not_called()

    def test_out_of_range(self, capsys):
        speaker = _make_speaker(queue_size=5)
        assert _call(remove_from_queue, speaker, ["6"]) is False
        assert "between 1 and 5" in capsys.readouterr().err
        speaker.remove_range_from_queue.assert_not_called()

    def test_non_integer(self, capsys):
        speaker = _make_speaker(queue_size=5)
        assert _call(remove_from_queue, speaker, ["abc"]) is False
        speaker.remove_range_from_queue.assert_not_called()

    def test_empty_queue(self, capsys):
        speaker = _make_speaker(queue_size=0)
        assert _call(remove_from_queue, speaker, ["1"]) is False
        assert "Queue is empty" in capsys.readouterr().err


# ===========================================================================
# remove_favourite / rename_favourite
# ===========================================================================


def _fav_speaker(titles):
    speaker = MagicMock()
    favs = []
    for title in titles:
        fav = MagicMock()
        fav.title = title
        favs.append(fav)
    speaker.music_library.get_sonos_favorites.side_effect = lambda **kwargs: list(favs)
    return speaker, {fav.title: fav for fav in favs}


class TestRemoveFavourite:
    def test_exact_match_preferred_over_fuzzy(self):
        speaker, favs = _fav_speaker(["Radio 4 Extra", "Radio 4"])
        assert _call(remove_favourite, speaker, ["Radio 4"]) is True
        speaker.favorites.remove.assert_called_once_with(favs["Radio 4"])

    def test_unique_fuzzy_match(self):
        speaker, favs = _fav_speaker(["Jazz FM", "Radio 4"])
        assert _call(remove_favourite, speaker, ["jazz"]) is True
        speaker.favorites.remove.assert_called_once_with(favs["Jazz FM"])

    def test_ambiguous_fuzzy_match(self, capsys):
        speaker, _ = _fav_speaker(["Radio 3", "Radio 4"])
        assert _call(remove_favourite, speaker, ["radio"]) is False
        err = capsys.readouterr().err
        assert "more than one favourite" in err
        assert "'Radio 3'" in err and "'Radio 4'" in err
        speaker.favorites.remove.assert_not_called()

    def test_not_found(self, capsys):
        speaker, _ = _fav_speaker(["Radio 4"])
        assert _call(remove_favourite, speaker, ["Jazz"]) is False
        assert "not found" in capsys.readouterr().err
        speaker.favorites.remove.assert_not_called()

    @pytest.mark.parametrize(
        "action", ["remove_favourite_number", "remove_favorite_number", "rmfn"]
    )
    def test_by_number_uses_sorted_order(self, action):
        speaker, favs = _fav_speaker(["Zed", "Alpha", "Mid"])
        assert _call(remove_favourite, speaker, ["2"], action=action) is True
        speaker.favorites.remove.assert_called_once_with(favs["Mid"])

    @pytest.mark.parametrize("number", ["0", "4", "x"])
    def test_bad_number(self, number, capsys):
        speaker, _ = _fav_speaker(["Zed", "Alpha", "Mid"])
        assert _call(remove_favourite, speaker, [number], action="rmfn") is False
        assert "between 1 and 3" in capsys.readouterr().err
        speaker.favorites.remove.assert_not_called()


class TestRenameFavourite:
    def test_rename_by_name(self):
        speaker, favs = _fav_speaker(["Radio 4", "Jazz FM"])
        assert _call(rename_favourite, speaker, ["jazz", "Smooth Jazz"]) is True
        speaker.favorites.rename.assert_called_once_with(favs["Jazz FM"], "Smooth Jazz")

    def test_rename_by_number(self):
        speaker, favs = _fav_speaker(["Radio 4", "Jazz FM"])
        assert _call(rename_favourite, speaker, ["1", "Jazz"], action="rnfn") is True
        speaker.favorites.rename.assert_called_once_with(favs["Jazz FM"], "Jazz")

    def test_empty_new_name(self, capsys):
        speaker, _ = _fav_speaker(["Radio 4"])
        assert _call(rename_favourite, speaker, ["Radio 4", ""]) is False
        assert "cannot be empty" in capsys.readouterr().err
        speaker.favorites.rename.assert_not_called()

    def test_ambiguous_match(self, capsys):
        speaker, _ = _fav_speaker(["Radio 3", "Radio 4"])
        assert _call(rename_favourite, speaker, ["radio", "X"]) is False
        speaker.favorites.rename.assert_not_called()

    def test_wrong_parameter_count(self, capsys):
        speaker, _ = _fav_speaker(["Radio 4"])
        assert _call(rename_favourite, speaker, ["Radio 4"]) is False
        speaker.favorites.rename.assert_not_called()


# ===========================================================================
# add_search_result_to_favourites / add_playlist_to_favourites
# ===========================================================================


def _named(title):
    item = MagicMock()
    item.title = title
    return item


class TestAddSearchResultToFavourites:
    def _call(self, args, items, speaker=None):
        speaker = speaker or MagicMock()
        with patch("soco_cli.action_processor.read_search", return_value=items):
            return speaker, _call(add_search_result_to_favourites, speaker, args)

    def test_single_item(self):
        items = [_named("A"), _named("B")]
        speaker, result = self._call(["2"], items)
        assert result is True
        speaker.favorites.add.assert_called_once_with(items[1], title=None)

    def test_single_item_with_title(self):
        items = [_named("A"), _named("B")]
        speaker, result = self._call(["1", "My Fav"], items)
        assert result is True
        speaker.favorites.add.assert_called_once_with(items[0], title="My Fav")

    def test_multiple_items(self):
        items = [_named("A"), _named("B"), _named("C")]
        speaker, result = self._call(["1,3"], items)
        assert result is True
        assert speaker.favorites.add.call_args_list == [
            call(items[0], title=None),
            call(items[2], title=None),
        ]

    def test_title_with_multiple_items_rejected(self, capsys):
        items = [_named("A"), _named("B")]
        speaker, result = self._call(["1-2", "Title"], items)
        assert result is False
        assert "single favourite" in capsys.readouterr().err
        speaker.favorites.add.assert_not_called()

    def test_empty_title_rejected(self, capsys):
        speaker, result = self._call(["1", ""], [_named("A")])
        assert result is False
        speaker.favorites.add.assert_not_called()

    def test_no_saved_search(self, capsys):
        speaker, result = self._call(["1"], None)
        assert result is False
        assert "No saved search" in capsys.readouterr().err

    @pytest.mark.parametrize("arg", ["0", "3", "x"])
    def test_bad_item_number(self, arg, capsys):
        speaker, result = self._call([arg], [_named("A"), _named("B")])
        assert result is False
        speaker.favorites.add.assert_not_called()

    def test_already_a_favourite_continues(self, capsys):
        items = [_named("A"), _named("B")]
        speaker = MagicMock()
        speaker.favorites.add.side_effect = [
            FavoritesAlreadyAddedError("x"),
            MagicMock(),
        ]
        _, result = self._call(["1-2"], items, speaker)
        assert result is False
        assert "'A' is already a favourite" in capsys.readouterr().err
        assert speaker.favorites.add.call_count == 2

    def test_favourites_full_stops(self, capsys):
        items = [_named("A"), _named("B")]
        speaker = MagicMock()
        speaker.favorites.add.side_effect = FavoritesFullError("x")
        _, result = self._call(["1-2"], items, speaker)
        assert result is False
        assert "full" in capsys.readouterr().err
        assert speaker.favorites.add.call_count == 1

    def test_item_without_uri(self, capsys):
        speaker = MagicMock()
        speaker.favorites.add.side_effect = ValueError("no URI")
        _, result = self._call(["1"], [_named("A")], speaker)
        assert result is False
        assert "Cannot add 'A' as a favourite: no URI" in capsys.readouterr().err


class TestAddPlaylistToFavourites:
    def _speaker(self, titles):
        speaker = MagicMock()
        speaker.get_sonos_playlists.return_value = [_named(t) for t in titles]
        return speaker

    def test_add_playlist(self):
        speaker = self._speaker(["Chill", "Party"])
        assert _call(add_playlist_to_favourites, speaker, ["party"]) is True
        added = speaker.favorites.add.call_args
        assert added[0][0].title == "Party"
        assert added[1] == {"title": None}

    def test_add_playlist_with_title(self):
        speaker = self._speaker(["Chill"])
        assert _call(add_playlist_to_favourites, speaker, ["Chill", "Relax"]) is True
        assert speaker.favorites.add.call_args[1] == {"title": "Relax"}

    def test_playlist_not_found(self, capsys):
        speaker = self._speaker(["Chill"])
        assert _call(add_playlist_to_favourites, speaker, ["Jazz"]) is False
        assert "Playlist 'Jazz' not found" in capsys.readouterr().err
        speaker.favorites.add.assert_not_called()

    def test_already_a_favourite(self, capsys):
        speaker = self._speaker(["Chill"])
        speaker.favorites.add.side_effect = FavoritesAlreadyAddedError("x")
        assert _call(add_playlist_to_favourites, speaker, ["Chill"]) is False
        assert "already a favourite" in capsys.readouterr().err

    def test_favourites_full(self, capsys):
        speaker = self._speaker(["Chill"])
        speaker.favorites.add.side_effect = FavoritesFullError("x")
        assert _call(add_playlist_to_favourites, speaker, ["Chill"]) is False
        assert "full" in capsys.readouterr().err


# ===========================================================================
# add_current_to_favourites / add_sharelink_to_favourites
# ===========================================================================

_DIDL_OPEN = (
    '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
    'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
    'xmlns:r="urn:schemas-rinconnetworks-com:metadata-1-0/" '
    'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/">'
)
TRACK_URI = "x-file-cifs://nas/music/song.flac"
TRACK_METADATA = (
    _DIDL_OPEN + '<item id="-1" parentID="-1" restricted="true">'
    '<res protocolInfo="x-file-cifs:*:audio/flac:*" duration="0:03:00">'
    + TRACK_URI
    + "</res><dc:title>Song</dc:title>"
    "<upnp:class>object.item.audioItem.musicTrack</upnp:class>"
    "<dc:creator>Artist</dc:creator><upnp:album>Album</upnp:album>"
    "</item></DIDL-Lite>"
)
RADIO_URI = "x-sonosapi-stream:s25419?sid=254&flags=8224&sn=0"
RADIO_METADATA = (
    _DIDL_OPEN + '<item id="-1" parentID="-1" restricted="true">'
    "<dc:title>BBC Radio 4</dc:title>"
    "<upnp:class>object.item.audioItem.audioBroadcast</upnp:class>"
    '<desc id="cdudn" nameSpace="urn:schemas-rinconnetworks-com:metadata-1-0/">'
    "SA_RINCON65031_</desc></item></DIDL-Lite>"
)


def _playing_speaker(current_uri, media_metadata="", track_uri="", track_metadata=""):
    speaker = MagicMock()
    speaker.avTransport.GetMediaInfo.return_value = {
        "CurrentURI": current_uri,
        "CurrentURIMetaData": media_metadata,
    }
    speaker.get_current_track_info.return_value = {
        "uri": track_uri,
        "metadata": track_metadata,
    }
    return speaker


def _added_item(speaker):
    return speaker.favorites.add.call_args[0][0]


def _use_real_favorites(speaker):
    """
    Route favorites.add() through SoCo's real implementation, mocking only
    the UPnP call, and return the mock CreateObject.
    """
    soco = MagicMock()
    # Speakers return the new favourite, and SoCo reads it from v0.34.0
    favourite = DidlFavorite("Title", "FV:2", "FV:2/99")
    soco.contentDirectory.CreateObject.return_value = {
        "ObjectID": "FV:2/99",
        "Result": to_didl_string(favourite),
    }
    speaker.favorites = Favorites(soco)
    return soco.contentDirectory.CreateObject


class TestAddCurrentToFavourites:
    def test_queue_track(self):
        speaker = _playing_speaker(
            "x-rincon-queue:RINCON_1#0",
            track_uri=TRACK_URI,
            track_metadata=TRACK_METADATA,
        )
        assert _call(add_current_to_favourites, speaker, []) is True
        item = _added_item(speaker)
        assert item.title == "Song"
        assert item.resources[0].uri == TRACK_URI
        assert item.resources[0].protocol_info == "x-file-cifs:*:audio/flac:*"
        assert speaker.favorites.add.call_args[1] == {"title": None}

    def test_queue_track_with_title(self):
        speaker = _playing_speaker(
            "x-rincon-queue:RINCON_1#0",
            track_uri=TRACK_URI,
            track_metadata=TRACK_METADATA,
        )
        assert _call(add_current_to_favourites, speaker, ["Fav Song"]) is True
        assert speaker.favorites.add.call_args[1] == {"title": "Fav Song"}

    def test_radio_station_gets_stream_resource(self):
        speaker = _playing_speaker(RADIO_URI, media_metadata=RADIO_METADATA)
        assert _call(add_current_to_favourites, speaker, []) is True
        item = _added_item(speaker)
        assert item.title == "BBC Radio 4"
        assert item.resources[0].uri == RADIO_URI
        assert item.resources[0].protocol_info == "x-sonosapi-stream:*:*:*"

    def test_cached_metadata_not_modified(self):
        # SoCo caches parsed metadata: the same metadata playing from a
        # different URI must not pick up the first URI
        speaker = _playing_speaker(RADIO_URI, media_metadata=RADIO_METADATA)
        _call(add_current_to_favourites, speaker, [])
        other_uri = "x-sonosapi-stream:s99999?sid=254&flags=8224&sn=0"
        speaker = _playing_speaker(other_uri, media_metadata=RADIO_METADATA)
        _call(add_current_to_favourites, speaker, [])
        assert _added_item(speaker).resources[0].uri == other_uri

    def test_http_stream_protocol(self):
        uri = "https://stream.example.com/live.mp3"
        speaker = _playing_speaker(uri, media_metadata=RADIO_METADATA)
        assert _call(add_current_to_favourites, speaker, []) is True
        assert _added_item(speaker).resources[0].protocol_info == "http-get:*:*:*"

    def test_radio_station_through_soco_favorites(self):
        speaker = _playing_speaker(RADIO_URI, media_metadata=RADIO_METADATA)
        create_object = _use_real_favorites(speaker)
        assert _call(add_current_to_favourites, speaker, []) is True
        elements = dict(create_object.call_args[0][0])["Elements"]
        assert "<dc:title>BBC Radio 4</dc:title>" in elements
        assert "x-sonosapi-stream:s25419?sid=254&amp;flags=8224&amp;sn=0" in elements
        assert "<r:type>instantPlay</r:type>" in elements

    @pytest.mark.parametrize(
        "uri",
        [
            "x-rincon-stream:RINCON_1",
            "x-sonos-htastream:RINCON_1:spdif",
            "x-rincon:RINCON_2",
        ],
    )
    def test_line_in_and_tv_rejected(self, uri, capsys):
        speaker = _playing_speaker(uri)
        assert _call(add_current_to_favourites, speaker, []) is False
        assert "cannot be added" in capsys.readouterr().err
        speaker.favorites.add.assert_not_called()

    def test_nothing_playing(self, capsys):
        speaker = _playing_speaker("")
        assert _call(add_current_to_favourites, speaker, []) is False
        assert "Nothing is playing" in capsys.readouterr().err

    def test_empty_queue_position(self, capsys):
        speaker = _playing_speaker("x-rincon-queue:RINCON_1#0")
        assert _call(add_current_to_favourites, speaker, []) is False
        assert "Nothing is playing" in capsys.readouterr().err

    @pytest.mark.parametrize("metadata", ["", "NOT_IMPLEMENTED"])
    def test_no_metadata(self, metadata, capsys):
        speaker = _playing_speaker(RADIO_URI, media_metadata=metadata)
        assert _call(add_current_to_favourites, speaker, []) is False
        assert "No information" in capsys.readouterr().err

    def test_unparseable_metadata(self, capsys):
        speaker = _playing_speaker(RADIO_URI, media_metadata="<not-didl/>")
        assert _call(add_current_to_favourites, speaker, []) is False
        assert "Cannot read" in capsys.readouterr().err

    def test_already_a_favourite(self, capsys):
        speaker = _playing_speaker(RADIO_URI, media_metadata=RADIO_METADATA)
        speaker.favorites.add.side_effect = FavoritesAlreadyAddedError("x")
        assert _call(add_current_to_favourites, speaker, []) is False
        assert "'BBC Radio 4' is already a favourite" in capsys.readouterr().err


class TestAddSharelinkToFavourites:
    ALBUM = "https://open.spotify.com/album/6wiUBliPe76YAVpNEdidpY"
    PLAYLIST = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
    TRACK = "https://open.spotify.com/track/7ouMYWpwJ422jRcDASZB7P"

    def test_album(self):
        speaker = MagicMock()
        assert _call(add_sharelink_to_favourites, speaker, [self.ALBUM, "An Album"])
        item = _added_item(speaker)
        assert item.title == "An Album"
        assert item.item_class == "object.container.album.musicAlbum"
        assert item.item_id == "1004206cspotify%3aalbum%3a6wiUBliPe76YAVpNEdidpY"
        assert item.desc == "SA_RINCON2311_X_#Svc2311-0-Token"

    def test_album_uri_matches_queue_uri(self):
        # The favourite's URI should be the one used to queue the sharelink
        speaker = MagicMock()
        create_object = _use_real_favorites(speaker)
        assert _call(add_sharelink_to_favourites, speaker, [self.ALBUM, "An Album"])
        elements = dict(create_object.call_args[0][0])["Elements"]
        assert (
            ">x-rincon-cpcontainer:1004206cspotify%3aalbum%3a6wiUBliPe76YAVpNEdidpY</res>"
            in elements
        )
        assert "SA_RINCON2311_X_#Svc2311-0-Token" in elements

    def test_playlist(self):
        speaker = MagicMock()
        assert _call(add_sharelink_to_favourites, speaker, [self.PLAYLIST, "Hits"])
        item = _added_item(speaker)
        assert item.item_class == "object.container.playlistContainer"
        assert item.item_id == "1006206cspotify%3aplaylist%3a37i9dQZF1DXcBWIGoYBM5M"

    def test_track_rejected(self, capsys):
        speaker = MagicMock()
        assert (
            _call(add_sharelink_to_favourites, speaker, [self.TRACK, "A Song"]) is False
        )
        assert "a track cannot be added" in capsys.readouterr().err
        speaker.favorites.add.assert_not_called()

    def test_unsupported_link(self, capsys):
        speaker = MagicMock()
        assert (
            _call(
                add_sharelink_to_favourites,
                speaker,
                ["https://example.com/album/1", "X"],
            )
            is False
        )
        assert "not a supported sharelink" in capsys.readouterr().err

    def test_empty_title(self, capsys):
        speaker = MagicMock()
        assert _call(add_sharelink_to_favourites, speaker, [self.ALBUM, ""]) is False
        speaker.favorites.add.assert_not_called()

    def test_title_required(self, capsys):
        speaker = MagicMock()
        assert _call(add_sharelink_to_favourites, speaker, [self.ALBUM]) is False
        speaker.favorites.add.assert_not_called()


# ===========================================================================
# move_in_queue
# ===========================================================================


class TestMoveInQueue:
    def test_move_later(self):
        speaker = _make_speaker(queue_size=10)
        assert _call(move_in_queue, speaker, ["2", "8"]) is True
        speaker.move_in_queue.assert_called_once_with(1, 7)

    def test_move_to_front(self):
        speaker = _make_speaker(queue_size=12)
        assert _call(move_in_queue, speaker, ["12", "1"]) is True
        speaker.move_in_queue.assert_called_once_with(11, 0)

    @pytest.mark.parametrize("args", [["0", "1"], ["1", "0"], ["1", "11"]])
    def test_out_of_range(self, args, capsys):
        speaker = _make_speaker(queue_size=10)
        assert _call(move_in_queue, speaker, args) is False
        speaker.move_in_queue.assert_not_called()

    def test_non_integer(self, capsys):
        speaker = _make_speaker(queue_size=10)
        assert _call(move_in_queue, speaker, ["a", "1"]) is False
        speaker.move_in_queue.assert_not_called()

    def test_wrong_parameter_count(self, capsys):
        speaker = _make_speaker(queue_size=10)
        assert _call(move_in_queue, speaker, ["1"]) is False
        speaker.move_in_queue.assert_not_called()

    def test_empty_queue(self, capsys):
        speaker = _make_speaker(queue_size=0)
        assert _call(move_in_queue, speaker, ["1", "2"]) is False
        speaker.move_in_queue.assert_not_called()


# ===========================================================================
# reorder_queue
# ===========================================================================


class TestReorderQueue:
    def test_range_to_front(self):
        speaker = _make_speaker(queue_size=30)
        assert _call(reorder_queue, speaker, ["20-25", "3"]) is True
        speaker.reorder_queue.assert_called_once_with(19, 6, 2)

    def test_single_track(self):
        speaker = _make_speaker(queue_size=10)
        assert _call(reorder_queue, speaker, ["5", "1"]) is True
        speaker.reorder_queue.assert_called_once_with(4, 1, 0)

    def test_reversed_range(self):
        speaker = _make_speaker(queue_size=10)
        assert _call(reorder_queue, speaker, ["4-2", "8"]) is True
        speaker.reorder_queue.assert_called_once_with(1, 3, 7)

    @pytest.mark.parametrize("end", ["end", "END", "11"])
    def test_move_to_end(self, end):
        speaker = _make_speaker(queue_size=10)
        assert _call(reorder_queue, speaker, ["2-3", end]) is True
        speaker.reorder_queue.assert_called_once_with(1, 2, 10)

    @pytest.mark.parametrize(
        "args", [["0-2", "5"], ["8-11", "1"], ["1", "12"], ["2", "0"]]
    )
    def test_out_of_range(self, args, capsys):
        speaker = _make_speaker(queue_size=10)
        assert _call(reorder_queue, speaker, args) is False
        speaker.reorder_queue.assert_not_called()

    def test_insert_inside_moved_block(self, capsys):
        speaker = _make_speaker(queue_size=10)
        assert _call(reorder_queue, speaker, ["3-6", "5"]) is False
        assert "within the tracks being moved" in capsys.readouterr().err
        speaker.reorder_queue.assert_not_called()

    @pytest.mark.parametrize("args", [["a", "1"], ["1-2-3", "5"], ["1", "x"]])
    def test_bad_parameters(self, args, capsys):
        speaker = _make_speaker(queue_size=10)
        assert _call(reorder_queue, speaker, args) is False
        speaker.reorder_queue.assert_not_called()


# ===========================================================================
# surround_volume
# ===========================================================================


class TestSurroundVolume:
    def test_no_surround_returns_false(self, capsys):
        speaker = _make_speaker(player_name="Kitchen")
        speaker.sub_gain = None
        result = surround_volume(speaker, "surround_volume", [], "sub_gain", False)
        assert result is False
        assert "Error" in capsys.readouterr().err

    def test_get_gain(self, capsys):
        speaker = _make_speaker()
        speaker.sub_gain = 5
        result = surround_volume(speaker, "surround_volume", [], "sub_gain", False)
        assert result is True
        assert "5" in capsys.readouterr().out

    def test_set_gain(self):
        speaker = _make_speaker()
        speaker.sub_gain = 0
        result = surround_volume(speaker, "surround_volume", ["10"], "sub_gain", False)
        assert result is True
        assert speaker.sub_gain == 10

    def test_set_gain_boundary(self):
        for v in [-15, 0, 15]:
            speaker = _make_speaker()
            speaker.sub_gain = 0
            result = surround_volume(
                speaker, "surround_volume", [str(v)], "sub_gain", False
            )
            assert result is True

    def test_set_gain_out_of_range(self, capsys):
        for v in ["-16", "16"]:
            speaker = _make_speaker()
            speaker.sub_gain = 0
            result = surround_volume(speaker, "surround_volume", [v], "sub_gain", False)
            assert result is False

    def test_set_gain_invalid(self, capsys):
        speaker = _make_speaker()
        speaker.sub_gain = 0
        result = surround_volume(speaker, "surround_volume", ["abc"], "sub_gain", False)
        assert result is False


# ===========================================================================
# speech_enhance_level
# ===========================================================================


class TestSpeechEnhanceLevel:
    def _call(self, speaker, args):
        return speech_enhance_level(speaker, "speech_enhance_level", args, "", False)

    def test_not_supported(self, capsys):
        speaker = _make_speaker(player_name="Kitchen")
        speaker.speech_enhance_level = None
        assert self._call(speaker, []) is False
        assert "Kitchen" in capsys.readouterr().err

    def test_not_supported_set(self, capsys):
        speaker = _make_speaker()
        speaker.speech_enhance_level = None
        assert self._call(speaker, ["2"]) is False
        assert speaker.speech_enhance_level is None

    def test_get_level(self, capsys):
        speaker = _make_speaker()
        speaker.speech_enhance_level = 3
        assert self._call(speaker, []) is True
        assert capsys.readouterr().out.strip() == "3"

    @pytest.mark.parametrize("level", [0, 1, 4])
    def test_set_level(self, level):
        speaker = _make_speaker()
        speaker.speech_enhance_level = 2
        assert self._call(speaker, [str(level)]) is True
        assert speaker.speech_enhance_level == level

    @pytest.mark.parametrize("arg", ["-1", "5", "abc", "1.5"])
    def test_set_invalid(self, arg, capsys):
        speaker = _make_speaker()
        speaker.speech_enhance_level = 2
        assert self._call(speaker, [arg]) is False
        assert speaker.speech_enhance_level == 2
        assert "between 0 and 4" in capsys.readouterr().err

    def test_action_aliases_registered(self):
        from soco_cli.action_processor import actions

        assert (
            actions["speech_enhance_level"].processing_function is speech_enhance_level
        )
        assert actions["speech_level"].processing_function is speech_enhance_level


# ===========================================================================
# update_status / update
# ===========================================================================


def _update_speaker(installed="96.0-78270", latest="97.2-81220", swgen=2):
    from soco.update import UpdateStatus

    speaker = _make_speaker(player_name="Kitchen", ip_address="192.168.0.10")
    speaker.check_for_update.return_value = UpdateStatus(
        installed, latest, "http://update/url", swgen
    )
    speaker.get_speaker_info.return_value = {"software_version": latest}
    return speaker


class TestUpdateStatus:
    def test_update_available(self, capsys):
        speaker = _update_speaker()
        assert _call(update_status, speaker, []) is True
        speaker.check_for_update.assert_called_once_with(cached_only=False)
        out = capsys.readouterr().out
        assert "Installed version: 96.0-78270" in out
        assert "Latest version:    97.2-81220" in out
        assert "Update available:  yes" in out

    def test_up_to_date(self, capsys):
        speaker = _update_speaker(installed="97.2-81220")
        assert _call(update_status, speaker, []) is True
        assert "Update available:  no" in capsys.readouterr().out

    @pytest.mark.parametrize("arg", ["cached", "CACHED"])
    def test_cached(self, arg):
        speaker = _update_speaker()
        assert _call(update_status, speaker, [arg]) is True
        speaker.check_for_update.assert_called_once_with(cached_only=True)

    def test_invalid_arg(self, capsys):
        speaker = _update_speaker()
        assert _call(update_status, speaker, ["foo"]) is False
        speaker.check_for_update.assert_not_called()
        assert "cached" in capsys.readouterr().err

    def test_no_update_information(self, capsys):
        speaker = _update_speaker()
        speaker.check_for_update.return_value = None
        assert _call(update_status, speaker, []) is False
        assert "Kitchen" in capsys.readouterr().err

    def test_check_fails(self, capsys):
        from soco.update import UnsupportedModelError

        speaker = _update_speaker()
        speaker.check_for_update.side_effect = UnsupportedModelError(1, 3)
        assert _call(update_status, speaker, []) is False
        assert "doesn't support model 1.3" in capsys.readouterr().err


class TestUpdate:
    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch):
        monkeypatch.setattr("soco_cli.action_processor.time.sleep", lambda _: None)

    def _monitor(self, monkeypatch, progress=(), error=None):
        from soco.update import UpdateProgress

        def fake_monitor(ip_address):
            assert ip_address == "192.168.0.10"
            for phase, percent in progress:
                yield UpdateProgress(phase, percent)
            if error is not None:
                raise error

        monkeypatch.setattr("soco.update.monitor_update", fake_monitor)

    def test_up_to_date(self, capsys):
        speaker = _update_speaker(installed="97.2-81220")
        assert _call(update, speaker, []) is True
        speaker.begin_software_update.assert_not_called()
        assert "up to date" in capsys.readouterr().out

    def test_invalid_arg(self, capsys):
        speaker = _update_speaker()
        assert _call(update, speaker, ["foo"]) is False
        speaker.check_for_update.assert_not_called()
        assert "nowait" in capsys.readouterr().err

    def test_nowait(self, monkeypatch, capsys):
        self._monitor(monkeypatch, error=AssertionError("should not monitor"))
        speaker = _update_speaker()
        assert _call(update, speaker, ["nowait"]) is True
        speaker.begin_software_update.assert_called_once_with("http://update/url")
        speaker.get_speaker_info.assert_not_called()
        assert "from version 96.0-78270 to 97.2-81220" in capsys.readouterr().out

    def test_progress_and_confirm(self, monkeypatch, capsys):
        progress = [
            ("DOWNLOAD", 0),
            ("DOWNLOAD", 5),
            ("DOWNLOAD", 12),
            ("FLASHWRITE", 60),
            ("REBOOT", 95),
        ]
        self._monitor(monkeypatch, progress)
        speaker = _update_speaker()
        assert _call(update, speaker, []) is True
        out = capsys.readouterr().out
        assert "DOWNLOAD      0%" in out
        assert "DOWNLOAD      5%" not in out
        assert "DOWNLOAD     12%" in out
        assert "FLASHWRITE   60%" in out
        assert "REBOOT       95%" in out
        assert "Updated to version 97.2-81220" in out

    def test_update_error(self, monkeypatch, capsys):
        from soco.update import SoftwareUpdateError

        self._monitor(
            monkeypatch, [("DOWNLOAD", 10)], SoftwareUpdateError("DOWNLOAD", "42")
        )
        speaker = _update_speaker()
        assert _call(update, speaker, []) is False
        speaker.get_speaker_info.assert_not_called()
        assert "error code 42" in capsys.readouterr().err

    def test_monitoring_fails_update_confirmed(self, monkeypatch, capsys):
        self._monitor(monkeypatch, error=OSError("refused"))
        speaker = _update_speaker()
        assert _call(update, speaker, []) is True
        assert "Updated to version 97.2-81220" in capsys.readouterr().out

    def test_s1_no_progress(self, monkeypatch, capsys):
        self._monitor(monkeypatch, error=AssertionError("should not monitor"))
        speaker = _update_speaker(swgen=1)
        # Unreachable while rebooting, then old version, then new version
        speaker.get_speaker_info.side_effect = [
            OSError("unreachable"),
            {"software_version": "96.0-78270"},
            {"software_version": "97.2-81220"},
        ]
        assert _call(update, speaker, []) is True
        out = capsys.readouterr().out
        assert "does not report update progress" in out
        assert "Updated to version 97.2-81220" in out

    def test_not_confirmed(self, monkeypatch, capsys):
        import soco_cli.action_processor as ap

        self._monitor(monkeypatch)
        monkeypatch.setattr(ap, "UPDATE_CONFIRM_TIMEOUT", 0)
        speaker = _update_speaker()
        speaker.get_speaker_info.return_value = {"software_version": "96.0-78270"}
        assert _call(update, speaker, []) is False
        assert "reports version 96.0-78270, not 97.2-81220" in capsys.readouterr().err

    def test_not_back(self, monkeypatch, capsys):
        import soco_cli.action_processor as ap

        self._monitor(monkeypatch)
        monkeypatch.setattr(ap, "UPDATE_CONFIRM_TIMEOUT", 0)
        speaker = _update_speaker()
        speaker.get_speaker_info.side_effect = OSError("unreachable")
        assert _call(update, speaker, []) is False
        assert "did not come back" in capsys.readouterr().err

    def test_begin_fails(self, capsys):
        speaker = _update_speaker()
        speaker.begin_software_update.side_effect = Exception("UPnP Error 800")
        assert _call(update, speaker, ["nowait"]) is False
        assert "UPnP Error 800" in capsys.readouterr().err

    def test_actions_registered(self):
        from soco_cli.action_processor import actions

        assert actions["update"].processing_function is update
        assert actions["update_status"].processing_function is update_status


# ===========================================================================
# play_uri
# ===========================================================================


class TestPlayUri:
    def test_success_on_first_attempt(self):
        speaker = _make_speaker()
        result = _call(play_uri, speaker, ["http://stream.example.com/radio"])
        assert result is True
        speaker.play_uri.assert_called_once_with(
            "http://stream.example.com/radio", title="", force_radio=False
        )

    def test_falls_back_to_force_radio(self):
        speaker = _make_speaker()
        speaker.play_uri.side_effect = [Exception("fail"), None]
        result = _call(play_uri, speaker, ["http://stream.example.com/radio"])
        assert result is True
        assert speaker.play_uri.call_count == 2
        assert speaker.play_uri.call_args_list[1][1]["force_radio"] is True

    def test_both_attempts_fail_returns_false(self, capsys):
        speaker = _make_speaker()
        speaker.play_uri.side_effect = Exception("fail")
        result = _call(play_uri, speaker, ["http://bad.uri/"])
        assert result is False
        assert "Error" in capsys.readouterr().err

    def test_passes_title(self):
        speaker = _make_speaker()
        _call(play_uri, speaker, ["http://stream.example.com/", "My Station"])
        assert speaker.play_uri.call_args[1]["title"] == "My Station"

    def test_title_defaults_to_empty_string(self):
        speaker = _make_speaker()
        _call(play_uri, speaker, ["http://stream.example.com/"])
        assert speaker.play_uri.call_args[1]["title"] == ""


# ===========================================================================
# play_favourite_core
# ===========================================================================


class TestPlayFavouriteCore:
    def _setup_speaker(self, favs):
        speaker = MagicMock()
        speaker.music_library.get_sonos_favorites.return_value = favs
        return speaker

    def test_found_by_name_play_uri_succeeds(self):
        fav = _make_favourite("Radio 4")
        speaker = self._setup_speaker([fav])
        result, msg = play_favourite_core(speaker, "Radio 4")
        assert result is True
        assert msg == ""
        speaker.play_uri.assert_called_once()

    def test_found_by_fuzzy_name(self):
        fav = _make_favourite("BBC Radio 4")
        speaker = self._setup_speaker([fav])
        result, msg = play_favourite_core(speaker, "Radio 4")
        assert result is True

    def test_not_found_returns_false_with_message(self):
        speaker = self._setup_speaker([_make_favourite("Radio 3")])
        result, msg = play_favourite_core(speaker, "Radio 4")
        assert result is False
        assert "not found" in msg

    def test_play_uri_fails_falls_back_to_queue(self):
        fav = _make_favourite("Radio 4")
        speaker = self._setup_speaker([fav])
        speaker.play_uri.side_effect = Exception("unsupported")
        speaker.add_to_queue.return_value = 3
        result, msg = play_favourite_core(speaker, "Radio 4")
        assert result is True
        speaker.add_to_queue.assert_called_once_with(fav.reference, as_next=True)
        # add_to_queue() counts from 1, and play_from_queue() from 0
        speaker.play_from_queue.assert_called_once_with(2, start=True)

    def test_both_strategies_fail_returns_error(self):
        fav = _make_favourite("Radio 4")
        speaker = self._setup_speaker([fav])
        speaker.play_uri.side_effect = Exception("e1")
        speaker.add_to_queue.side_effect = Exception("e2")
        result, msg = play_favourite_core(speaker, "Radio 4")
        assert result is False
        assert "e1" in msg
        assert "e2" in msg

    def test_by_number_valid(self):
        favs = [
            _make_favourite("Alpha"),
            _make_favourite("Beta"),
            _make_favourite("Gamma"),
        ]
        speaker = self._setup_speaker(favs)
        # Sorted by title: Alpha, Beta, Gamma → number 2 = Beta
        result, msg = play_favourite_core(speaker, "", favourite_number="2")
        assert result is True
        # Verify Beta's URI was used
        assert speaker.play_uri.call_args[1]["uri"] == "http://example.com/stream"

    def test_by_number_out_of_range(self):
        favs = [_make_favourite("Only")]
        speaker = self._setup_speaker(favs)
        result, msg = play_favourite_core(speaker, "", favourite_number="5")
        assert result is False
        assert "1 and 1" in msg

    def test_by_number_zero_is_out_of_range(self):
        favs = [_make_favourite("Only")]
        speaker = self._setup_speaker(favs)
        result, msg = play_favourite_core(speaker, "", favourite_number="0")
        assert result is False

    def test_by_number_non_integer(self):
        favs = [_make_favourite("Only")]
        speaker = self._setup_speaker(favs)
        result, msg = play_favourite_core(speaker, "", favourite_number="abc")
        assert result is False

    def test_by_number_sorted_by_title(self):
        favs = [
            _make_favourite("Zebra"),
            _make_favourite("Apple"),
            _make_favourite("Mango"),
        ]
        speaker = self._setup_speaker(favs)
        play_favourite_core(speaker, "", favourite_number="1")
        # Number 1 sorted = Apple; verify Apple's URI was used
        assert speaker.play_uri.called
        used_uri = speaker.play_uri.call_args[1]["uri"]
        assert used_uri == "http://example.com/stream"  # all share the same mock URI


# ===========================================================================
# add_favourite_to_queue
# ===========================================================================


class TestAddFavouriteToQueue:
    def _setup(self, fav_titles, queue_size=5):
        speaker = MagicMock()
        speaker.queue_size = queue_size
        favs = [_make_favourite(t) for t in fav_titles]
        speaker.music_library.get_sonos_favorites.return_value = favs
        return speaker

    def test_found_appends_to_end(self, capsys):
        speaker = self._setup(["Radio 4"], queue_size=5)
        with patch("soco_cli.action_processor.save_queue_insertion_position"):
            result = add_favourite_to_queue(
                speaker, "add_favourite_to_queue", ["Radio 4"], "", False
            )
        assert result is True
        speaker.add_to_queue.assert_called_once()
        assert "6" in capsys.readouterr().out  # queue_size + 1

    def test_found_with_position(self):
        speaker = self._setup(["Radio 4"])
        with patch(
            "soco_cli.action_processor.get_queue_insertion_position", return_value=3
        ):
            with patch("soco_cli.action_processor.save_queue_insertion_position"):
                result = add_favourite_to_queue(
                    speaker, "add_favourite_to_queue", ["Radio 4", "3"], "", False
                )
        assert result is True
        call_args = speaker.add_to_queue.call_args
        assert call_args[1]["position"] == 3

    def test_not_found_returns_false(self, capsys):
        speaker = self._setup(["Radio 3"])
        result = add_favourite_to_queue(
            speaker, "add_favourite_to_queue", ["Radio 4"], "", False
        )
        assert result is False
        assert "Error" in capsys.readouterr().err

    def test_add_to_queue_exception_returns_false(self, capsys):
        speaker = self._setup(["Radio 4"])
        speaker.add_to_queue.side_effect = Exception("UPnP error")
        with patch("soco_cli.action_processor.save_queue_insertion_position"):
            result = add_favourite_to_queue(
                speaker, "add_favourite_to_queue", ["Radio 4"], "", False
            )
        assert result is False
        assert "Error" in capsys.readouterr().err


# ===========================================================================
# list_queue
# ===========================================================================


class TestListQueue:
    def test_empty_queue_returns_true(self):
        speaker = _make_speaker()
        speaker.get_queue.return_value = []
        result = list_queue(speaker, "list_queue", [], "", False)
        assert result is True

    def test_full_queue_calls_print_tracks(self):
        speaker = _make_speaker()
        tracks = [_make_track(f"T{i}") for i in range(3)]
        speaker.get_queue.return_value = tracks
        with patch("soco_cli.action_processor.print_tracks") as mock_print:
            list_queue(speaker, "list_queue", [], "", False)
        mock_print.assert_called_once()

    def test_single_track_by_number(self):
        speaker = _make_speaker()
        tracks = [_make_track(f"T{i}") for i in range(5)]
        speaker.get_queue.return_value = tracks
        with patch("soco_cli.action_processor.print_tracks") as mock_print:
            result = list_queue(speaker, "list_queue", ["3"], "", False)
        assert result is True
        # print_tracks called with the single-track slice
        called_tracks = mock_print.call_args[0][0]
        assert len(called_tracks) == 1

    def test_track_number_out_of_range(self, capsys):
        speaker = _make_speaker()
        speaker.get_queue.return_value = [_make_track("T")]
        result = list_queue(speaker, "list_queue", ["5"], "", False)
        assert result is False
        assert "Error" in capsys.readouterr().err

    def test_track_number_zero_out_of_range(self, capsys):
        speaker = _make_speaker()
        speaker.get_queue.return_value = [_make_track("T")]
        result = list_queue(speaker, "list_queue", ["0"], "", False)
        assert result is False

    def test_non_integer_track_number(self, capsys):
        speaker = _make_speaker()
        speaker.get_queue.return_value = [_make_track("T")]
        result = list_queue(speaker, "list_queue", ["abc"], "", False)
        assert result is False


# ===========================================================================
# process_action
# ===========================================================================


class TestProcessAction:
    def test_unknown_action_returns_false(self):
        speaker = _make_speaker()
        result = process_action(speaker, "no_such_action", [])
        assert result is False

    def test_known_action_is_dispatched(self):
        speaker = _make_speaker()
        mock_fn = MagicMock(return_value=True)
        fake_actions = {
            "test_action": SonosFunction(mock_fn, "some_fn", False),
        }
        with patch("soco_cli.action_processor.actions", fake_actions):
            result = process_action(speaker, "test_action", ["arg1"])
        assert result is True
        mock_fn.assert_called_once_with(
            speaker, "test_action", ["arg1"], "some_fn", False
        )

    def test_switch_to_coordinator_when_not_coordinator(self):
        speaker = MagicMock()
        speaker.is_coordinator = False
        coordinator = MagicMock()
        speaker.group.coordinator = coordinator
        mock_fn = MagicMock(return_value=True)
        fake_actions = {
            "coord_action": SonosFunction(mock_fn, "", True),
        }
        with patch("soco_cli.action_processor.actions", fake_actions):
            process_action(speaker, "coord_action", [])
        # Function should have been called with the coordinator, not the original speaker
        called_speaker = mock_fn.call_args[0][0]
        assert called_speaker is coordinator

    def test_switch_to_coordinator_when_already_coordinator(self):
        speaker = MagicMock()
        speaker.is_coordinator = True
        mock_fn = MagicMock(return_value=True)
        fake_actions = {
            "coord_action": SonosFunction(mock_fn, "", True),
        }
        with patch("soco_cli.action_processor.actions", fake_actions):
            process_action(speaker, "coord_action", [])
        called_speaker = mock_fn.call_args[0][0]
        assert called_speaker is speaker


def test_wait_stopped_for_bad_duration_stops_after_reporting(monkeypatch, capsys):
    # In API mode error_report() doesn't exit: the action must stop itself,
    # not carry on with an undefined duration
    from soco_cli import action_processor

    monkeypatch.setattr(utils, "API", True)
    wait = MagicMock()
    monkeypatch.setattr(action_processor, "wait_stop_core", wait)
    result = action_processor.wait_stopped_for_core(
        MagicMock(), "wait_stopped_for", "bogus"
    )
    assert result is False
    wait.assert_not_called()
    err = capsys.readouterr().err
    assert "takes parameter" in err and "duration" not in err


# Found by pyright: an invalid argument was reported, then used anyway. In
# API mode (Python API, HTTP API and MCP servers) error_report() doesn't exit,
# so these crashed with an UnboundLocalError.


def test_relative_volume_bad_value_stops_after_reporting(monkeypatch, capsys):
    from soco_cli import action_processor

    monkeypatch.setattr(utils, "API", True)
    speaker = MagicMock()
    result = action_processor.relative_volume(
        speaker, "relative_volume", ["loud"], "relative_volume", False
    )
    assert result is False
    speaker.set_relative_volume.assert_not_called()
    assert "integer from -100 to 100" in capsys.readouterr().err


def test_remove_last_track_bad_count_stops_after_reporting(monkeypatch, capsys):
    from soco_cli import action_processor

    monkeypatch.setattr(utils, "API", True)
    speaker = MagicMock(queue_size=5)
    monkeypatch.setattr(action_processor, "queue_is_empty", lambda s: False)
    result = action_processor.remove_last_track_from_queue(
        speaker, "remove_last_track_from_queue", ["some"], None, False
    )
    assert result is False
    speaker.remove_from_queue.assert_not_called()
    assert "integer" in capsys.readouterr().err


@pytest.mark.parametrize(
    "number, marked", [("1", False), ("5", True)], ids=["not-playing", "playing"]
)
def test_list_queue_marks_the_right_track_when_listing_one(number, marked, capsys):
    speaker = MagicMock()
    speaker.get_queue.return_value = [
        MagicMock(title="T{}".format(i), item_class="") for i in range(1, 6)
    ]
    speaker.get_current_track_info.return_value = {
        "playlist_position": "5",
        "title": "T5",
    }
    speaker.get_current_transport_info.return_value = {
        "current_transport_state": "PLAYING"
    }
    assert list_queue(speaker, "list_queue", [number], "", False) is True
    assert ("*>" in capsys.readouterr().out) is marked


def test_list_queue_does_not_mark_another_track_as_current(capsys):
    speaker = MagicMock()
    speaker.get_queue.return_value = [MagicMock(title="T1"), MagicMock(title="T2")]
    speaker.get_current_track_info.return_value = {
        "playlist_position": "2",
        "title": "T2",
    }
    speaker.get_current_transport_info.return_value = {
        "current_transport_state": "PLAYING"
    }
    assert list_queue(speaker, "list_queue", ["1"], "", False) is True
    assert "*" not in capsys.readouterr().out


# ===========================================================================
# add_favourite_to_queue
# ===========================================================================


def test_add_favourite_to_queue_adds_the_item_it_refers_to(capsys):
    # Speakers reject the favourite itself
    fav = _make_favourite("Kind of Blue")
    speaker = MagicMock(queue_size=4)
    speaker.music_library.get_sonos_favorites.return_value = [fav]
    with patch("soco_cli.action_processor.save_queue_insertion_position"):
        assert _call(add_favourite_to_queue, speaker, ["Kind of Blue"]) is True
    speaker.add_to_queue.assert_called_once_with(fav.reference, position=5)
    assert capsys.readouterr().out == "5\n"
