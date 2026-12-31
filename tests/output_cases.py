"""
Fake speakers, and one case for each kind of output that an action can produce.

Each case is used twice: test_text_output.py checks the text against
text_output.json, and test_json_output.py checks the '--json' result.
"""

from collections import namedtuple
from datetime import time
from types import SimpleNamespace

Case = namedtuple("Case", "id action args speaker result search")

ALBUM_ART = "http://192.168.0.42:1400/getaa?u=1"
DIDL = (
    '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/"'
    ' xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"'
    ' xmlns:r="urn:schemas-rinconnetworks-com:metadata-1-0/"><item>{}</item></DIDL-Lite>'
)


class Results(list):
    """Stands in for SoCo's SearchResult."""

    def __init__(self, items, search_type="tracks"):
        super().__init__(items)
        self.search_type = search_type


def item(title, artist="Bach", album="Suites", kind="musicTrack", uri=None):
    return SimpleNamespace(
        title=title,
        creator=artist,
        album=album,
        item_id="ID:" + title,
        item_class="object.item.audioItem." + kind,
        resources=[SimpleNamespace(uri=uri or "x-file:" + title)],
    )


def track_json(position, title, artist="Bach", album="Suites", kind="track", **extra):
    result = {
        "position": position,
        "type": kind,
        "title": title,
        "artist": artist,
        "album": album,
        "uri": "x-file:" + title,
    }
    result.update(extra)
    return result


QUEUE = [
    item("Prelude"),
    item("Café", artist=None, album=""),
    item("Episode 1", artist="Show", album=None, kind="podcast"),
    item("Chapter 1", artist="Author", album="Book", kind="audioBook"),
    item("Gavotte"),
]
QUEUE_JSON = [
    track_json(1, "Prelude"),
    track_json(2, "Café", artist=None, album=None),
    track_json(3, "Episode 1", artist="Show", album=None, kind="podcast"),
    track_json(4, "Chapter 1", artist="Author", album="Book", kind="audiobook"),
    track_json(5, "Gavotte"),
]


def with_current(tracks, current):
    return [dict(t, current=t["position"] == current) for t in tracks]


def album(title, artist="Bach"):
    return SimpleNamespace(
        title=title,
        creator=artist,
        item_id="ID:" + title,
        item_class="object.container.album.musicAlbum",
    )


ALBUMS = [album("Suites"), album("Partitas", None)]
ALBUMS_JSON = [
    {"position": 1, "title": "Suites", "artist": "Bach"},
    {"position": 2, "title": "Partitas", "artist": None},
]


class Library:
    library_updating = False
    daily_index_refresh_time = time(3, 30)

    def __init__(self, empty=False):
        self.empty = empty

    def _list(self, items, search_type="tracks"):
        return Results([] if self.empty else items, search_type)

    def get_sonos_favorites(self, complete_result=False):
        favourites = [item("Radio 4"), item("Radio 3")]
        for favourite in favourites:
            favourite.reference = item(favourite.title)
        return self._list(favourites)

    get_favorite_radio_stations = get_playlists = get_sonos_favorites

    def list_library_shares(self):
        return [] if self.empty else ["//nas/b", "//nas/a"]

    def browse_by_idstring(self, kind, item_id, max_items=None):
        return self._list(QUEUE[:2])

    def get_albums(self, complete_result=False):
        return self._list(ALBUMS, "albums")

    def get_artists(self, complete_result=False):
        return self._list([item("Bach"), item("Händel")], "artists")

    def start_library_update(self, full=False):
        pass

    def add_library_share(self, share):
        pass

    def get_music_library_information(
        self, kind, search_term="", subcategories=None, **_
    ):
        if kind == "artists" and subcategories is None:
            return self._list([item("Bach")], "artists")
        if kind == "artists" and subcategories[0] == "":
            return self._list(QUEUE[:2], "artists")
        if kind == "artists":
            return self._list([album("All")] + ALBUMS, "albums")
        return self._list(ALBUMS if kind == "albums" else QUEUE[:2], kind)


class Speaker(SimpleNamespace):
    """Compares by identity, as SoCo objects do."""

    __hash__ = object.__hash__

    def __eq__(self, other):
        return self is other


def track_info(**changes):
    info = {
        "title": "Gavotte",
        "artist": "Bach",
        "album": "Suites",
        "album_art": ALBUM_ART,
        "position": "0:01:05",
        "playlist_position": "5",
        "duration": "0:03:25",
        "uri": "x-file:Gavotte",
        "metadata": DIDL.format(
            "<dc:title>Gavotte</dc:title>"
            "<upnp:class>object.item.audioItem.musicTrack</upnp:class>"
        ),
    }
    info.update(changes)
    return info


SPEAKER_INFO = {
    "zone_name": "Gym",
    "model_name": "Sonos Era 300",
    "model_number": "S41",
    "hardware_version": "1.0",
    "software_version": "85.0",
    "display_version": "17.1",
    "uid": "RINCON_1",
}


def no_events():
    raise OSError("No events")


def make_speaker(name="Gym", ip="192.168.0.42", info=None, state="PLAYING", **changes):
    info = track_info() if info is None else info
    uri = info["uri"]
    speaker = Speaker(
        player_name=name,
        ip_address=ip,
        port=1400,
        household_id="Sonos_1",
        is_coordinator=True,
        is_visible=True,
        is_bridge=False,
        is_soundbar=True,
        is_playing_line_in=uri.startswith("x-rincon-stream"),
        is_playing_radio=uri.startswith("x-sonosapi"),
        is_playing_tv=uri.startswith("x-sonos-htastream"),
        speaker_info=dict(SPEAKER_INFO),
        get_speaker_info=lambda: dict(SPEAKER_INFO),
        music_library=Library(),
        volume=25,
        mute=False,
        bass=-2,
        treble=3,
        balance=(100, 80),
        loudness=True,
        cross_fade=False,
        night_mode=True,
        dialog_mode=False,
        status_light=True,
        sub_enabled=True,
        surround_enabled=False,
        surround_full_volume_enabled=True,
        surround_volume_music=4,
        surround_volume_tv=-3,
        sub_gain=5,
        sub_crossover=80,
        volume_limit=90,
        features={
            "RCA_LINE_IN": False,
            "35MM_LINE_IN": True,
            "WIFI": True,
            "USB_LINEIN": False,
            "INTERNAL_LINEIN": False,
        },
        line_in_level=(4, 6),
        line_in_attributes=("CD Player", "AudioComponent"),
        get_autoplay_room_uuid=lambda source: "",
        get_autoplay_linked_zones=lambda source: True,
        set_autoplay_linked_zones=lambda source, enabled: None,
        get_use_autoplay_volume=lambda source: source == "TV",
        get_autoplay_volume=lambda source: 20,
        height_channel_level=-1,
        sub_polarity=True,
        has_ht_control=True,
        ir_repeater_enabled=True,
        ir_signal_light=False,
        reset_basic_eq=lambda: None,
        speech_enhance_level=2,
        audio_delay=1,
        soundbar_audio_input_format="Dolby Atmos",
        mic_enabled=True,
        buttons_enabled=True,
        fixed_volume=False,
        trueplay=True,
        boot_seqnum=44,
        has_satellites=False,
        is_satellite=False,
        has_subwoofer=True,
        is_subwoofer=False,
        shuffle=True,
        repeat="ONE",
        play_mode="SHUFFLE_NOREPEAT",
        queue_size=5,
        available_actions=["Play", "Pause"],
        get_queue=lambda max_items=None: list(QUEUE),
        get_sonos_playlists=lambda complete_result=False: [
            item("Zen"),
            item("Ambient"),
        ],
        add_to_queue=lambda item, position=0: position,
        add_uri_to_queue=lambda uri, **_: 6,
        ramp_to_volume=lambda volume: 7,
        get_sleep_timer=lambda: None,
        set_sleep_timer=lambda duration: None,
        pause=lambda: None,
        get_battery_info=lambda: {
            "Health": "GREEN",
            "Level": 98,
            "Temperature": "NORMAL",
            "PowerSource": "BATTERY",
        },
        get_current_track_info=lambda: dict(info),
        get_current_transport_info=lambda: {"current_transport_state": state},
        get_current_media_info=lambda: {"channel": "", "uri": uri},
        avTransport=SimpleNamespace(subscribe=no_events),
        check_for_update=lambda cached_only=False: SimpleNamespace(
            installed_version="85.0", latest_version="86.0", update_available=True
        ),
    )
    for key, value in changes.items():
        setattr(speaker, key, value)
    if "group" not in changes:
        make_group(speaker)
    return speaker


class Members(list):
    """Group members, in a fixed order so that the text can be checked."""


def make_group(coordinator, *others):
    group = SimpleNamespace(
        coordinator=coordinator,
        members=Members([coordinator] + list(others)),
        volume=30,
        mute=True,
    )
    for speaker in group.members:
        speaker.group = group
        speaker.is_coordinator = speaker is coordinator
    return group


def make_home():
    """Gym leads a group with Study and Attic; Kitchen has a hidden Sub."""
    gym = make_speaker()
    study = make_speaker("Study", "192.168.0.39", state="STOPPED")
    attic = make_speaker("Attic", "192.168.0.38")
    kitchen = make_speaker("Kitchen", "192.168.0.30", state="PAUSED_PLAYBACK")
    sub = make_speaker("Kitchen", "192.168.0.31", is_visible=False)

    def bonded():
        raise OSError("Bonded")

    sub.get_current_transport_info = bonded
    groups = [make_group(gym, study, attic), make_group(kitchen, sub)]
    everyone = [gym, study, attic, kitchen, sub]
    for speaker in everyone:
        speaker.all_groups = groups
        speaker.all_zones = everyone
        speaker.visible_zones = everyone[:-1]
    return gym, study, attic, kitchen, sub


def home(index=0, **changes):
    speaker = make_home()[index]
    for key, value in changes.items():
        setattr(speaker, key, value)
    return speaker


def home_with_problems():
    """As make_home(), plus a bridge and a speaker that can't be read."""
    speakers = list(make_home())
    bridge = make_speaker("Bridge", "192.168.0.50", is_bridge=True)
    del bridge.volume
    broken = make_speaker("Loft", "192.168.0.51")

    def fails():
        raise OSError("Timed out")

    broken.get_speaker_info = fails
    speakers[0].all_zones = speakers + [bridge, broken]
    return speakers[0]


def alarm(alarm_id, zone, start, metadata="", uri="", duration=None, **changes):
    values = dict(
        alarm_id=alarm_id,
        zone=zone,
        start_time=start,
        duration=duration,
        recurrence="DAILY",
        enabled=True,
        program_metadata=metadata,
        program_uri=uri,
        play_mode="NORMAL",
        volume=20,
        include_linked_zones=False,
    )
    values.update(changes)
    return Speaker(**values)


def alarm_home():
    gym, study, _, _, _ = make_home()
    gym.fake_alarms = [
        alarm("12", study, time(7, 30), uri=None, enabled=False),
        alarm(
            "3",
            gym,
            time(6, 45),
            metadata="<dc:title>Rock &amp; Roll, etc</dc:title>",
            duration=time(1, 30),
            include_linked_zones=True,
        ),
        alarm("7", gym, time(7, 30)),
    ]
    return gym


def alarm_json(alarm_id, speaker, start, title, duration=None, **changes):
    values = dict(
        id=alarm_id,
        speaker=speaker,
        start_time=start,
        duration=duration,
        recurrence="DAILY",
        enabled=True,
        title=title,
        play_mode="NORMAL",
        volume=20,
        include_grouped=False,
    )
    values.update(changes)
    return values


ALARMS_JSON = [
    alarm_json(
        "3", "Gym", "06:45", "Rock & Roll, etc", duration=5400, include_grouped=True
    ),
    alarm_json("7", "Gym", "07:30", None),
    alarm_json("12", "Study", "07:30", "Sonos Chime", enabled=False),
]


def speaker_json(name, ip, **changes):
    values = dict(
        name=name,
        ip_address=ip,
        visible=True,
        coordinator=name,
        volume=25,
        mute=False,
        state="PLAYING",
        model_name="Era 300",
        model_number="S41",
        hardware_version="1.0",
        software_version="85.0",
        display_version="17.1",
    )
    values.update(changes)
    return values


SYSINFO_JSON = [
    speaker_json("Attic", "192.168.0.38", coordinator="Gym"),
    speaker_json("Bridge", "192.168.0.50", volume=None, mute=None, state=None),
    speaker_json("Gym", "192.168.0.42"),
    speaker_json("Kitchen", "192.168.0.30", state="PAUSED_PLAYBACK"),
    speaker_json(
        "Kitchen", "192.168.0.31", visible=False, coordinator="Kitchen", state=None
    ),
    dict.fromkeys(speaker_json("", ""), None),
    speaker_json("Study", "192.168.0.39", coordinator="Gym"),
]
SYSINFO_JSON[5].update(name="Loft", ip_address="192.168.0.51")


def playing(info, channel="", **changes):
    def make():
        speaker = make_speaker(info=info, **changes)
        speaker.get_current_media_info = lambda: {
            "channel": channel,
            "uri": info["uri"],
        }
        return speaker

    return make


def now_playing_json(**changes):
    values = dict(
        state="PLAYING",
        type="track",
        title="Gavotte",
        artist="Bach",
        album="Suites",
        channel=None,
        position=5,
        duration=205,
        elapsed=65,
        uri="x-file:Gavotte",
        album_art=ALBUM_ART,
    )
    values.update(changes)
    return values


NOTHING = dict(
    title="", artist="", album="", album_art="", position="0:00:00", metadata=""
)
RADIO = track_info(
    title="News",
    artist="",
    album="",
    position="0:10:00",
    playlist_position="1",
    duration="0:00:00",
    uri="x-sonosapi-stream:s1",
    metadata=DIDL.format("<dc:creator>BBC</dc:creator>"),
)
UNTITLED_RADIO = dict(RADIO, title="s1.m3u", artist="BBC", album_art="")
PODCAST = track_info(
    title="Episode 1",
    artist="Someone",
    album="Something",
    playlist_position="2",
    uri="x-sonos-http:p1",
    metadata=DIDL.format(
        "<dc:title>Episode 1</dc:title><r:podcast>The Show</r:podcast>"
        "<r:releaseDate>2026-12-01T00:00:00Z</r:releaseDate>"
        "<upnp:class>object.item.audioItem.podcast</upnp:class>"
    ),
)
AUDIOBOOK = track_info(
    title="Chapter 1",
    artist="Author",
    album="Something",
    uri="x-sonos-http:b1",
    metadata=DIDL.format(
        "<dc:title>Chapter 1</dc:title><r:narrator>Reader</r:narrator>"
        "<upnp:class>object.item.audioItem.audioBook.chapter</upnp:class>"
    ),
)
LINE_IN = track_info(
    uri="x-rincon-stream:RINCON_1",
    duration="NOT_IMPLEMENTED",
    **dict(NOTHING, position="NOT_IMPLEMENTED"),
)
TV = track_info(uri="x-sonos-htastream:RINCON_1:spdif", duration="0:00:00", **NOTHING)
IDLE = track_info(uri="", duration="0:00:00", playlist_position="0", **NOTHING)
LOCAL_FILE = track_info(
    title="Bell", duration="0:00:00", uri="http://192.168.0.9:54000/Bell.ogg"
)
UNTITLED = track_info(title="")

EMPTY = {"title": None, "artist": None, "album": None, "position": None}
EMPTY.update(duration=None, elapsed=None, album_art=None)


def groupstatus_json(grouped, bonded, is_coordinator, coordinator, ip):
    return {
        "grouped": grouped,
        "bonded": bonded,
        "is_coordinator": is_coordinator,
        "coordinator": coordinator,
        "coordinator_ip": ip,
    }


CASES = []


def case(case_id, args, speaker, result, search=None):
    words = args.split()
    CASES.append(Case(case_id, words[0], words[1:], speaker, result, search))


# On/off and yes/no
for _action, _result in [
    ("cross_fade", False),
    ("dialog_mode", False),
    ("loudness", True),
    ("mute", False),
    ("group_mute", True),
    ("night_mode", True),
    ("status_light", True),
    ("sub_enabled", True),
    ("surround_enabled", False),
    ("surround_full_volume_enabled", True),
    ("buttons", True),
    ("fixed_volume", False),
    ("trueplay", True),
    ("shuffle", True),
    ("mic_enabled", True),
    ("has_satellites", False),
    ("has_subwoofer", True),
    ("is_satellite", False),
    ("is_subwoofer", False),
    ("playing_tv", False),
    ("is_indexing", False),
    # Numbers
    ("volume", 25),
    ("group_volume", 30),
    ("bass", -2),
    ("treble", 3),
    ("balance", -20),
    ("sub_gain", 5),
    ("sub_crossover", 80),
    ("volume_limit", 90),
    ("line_in_level", {"left": 4, "right": 6}),
    ("line_in_name", "CD Player"),
    ("line_in_autoplay", None),
    ("line_in_autoplay_group", True),
    ("line_in_autoplay_volume", None),
    ("tv_autoplay", None),
    ("tv_autoplay_group", True),
    ("tv_autoplay_volume", 20),
    ("height_channel_level", -1),
    ("sub_polarity", "inverted"),
    ("ir_repeater", True),
    ("ir_signal_light", False),
    ("reset_eq", None),
    ("reindex_time", "03:30"),
    ("features", ["35MM_LINE_IN", "WIFI"]),
    ("surround_volume_music", 4),
    ("surround_volume_tv", -3),
    ("speech_enhance_level", 2),
    ("tv_audio_delay", 1),
    ("queue_length", 5),
    ("queue_position", 5),
    ("reboot_count", 44),
    ("sleep_timer", 0),
    # Text
    ("state", "PLAYING"),
    ("play_mode", "SHUFFLE_NOREPEAT"),
    ("repeat", "one"),
    ("audio_format", "Dolby Atmos"),
    ("get_uri", "x-file:Gavotte"),
    ("get_channel", None),
    ("album_art", ALBUM_ART),
    ("reindex", "started"),
    ("available_actions", ["Play", "Pause"]),
    # Changing a setting, or nothing to report
    ("pause", None),
]:
    case(_action, _action, make_speaker, _result)

for _args in [
    "mute on",
    "volume 10",
    "bass 1",
    "balance 5",
    "sub_gain 1",
    "sub_crossover 90",
    "volume_limit 50",
    "line_in_autoplay_group off",
    "add_library_share //nas/a",
    "surround_volume_tv 1",
    "speech_enhance_level 1",
    "tv_audio_delay 2",
    "shuffle off",
    "repeat all",
    "play_mode normal",
    "buttons off",
    "trueplay off",
    "fixed_volume on",
    "sleep_timer 10m",
]:
    case(_args, _args, make_speaker, None)

case("ramp", "ramp_to_volume 40", make_speaker, 7)
case("repeat-all", "repeat", lambda: make_speaker(repeat=True), "all")
case("repeat-off", "repeat", lambda: make_speaker(repeat=False), "off")
case("shuffle-off", "shuffle", lambda: make_speaker(shuffle=False), False)
case(
    "no-audio-format",
    "audio_format",
    lambda: make_speaker(soundbar_audio_input_format=None),
    None,
)
case(
    "reindexing",
    "reindex",
    lambda: make_speaker(music_library=SimpleNamespace(library_updating=True)),
    "in_progress",
)

# Adding to the queue
case("add-favourite", "add_favourite_to_queue Radio", make_speaker, 6)
case("add-playlist", "add_playlist_to_queue Zen 2", make_speaker, 2)
case("add-library-playlist", "add_library_playlist_to_queue Radio", make_speaker, 6)
case("add-uri", "add_uri_to_queue http://a/b.mp3 1", make_speaker, 1)
case("queue-album", "queue_album Suites", make_speaker, 6)
case("queue-track", "queue_track Gavotte 3", make_speaker, 3)
case("queue-results", "queue_search_results 1", make_speaker, 6, Results(QUEUE))

# Lists of music
_FAVOURITES = [
    {"position": 1, "title": "Radio 3"},
    {"position": 2, "title": "Radio 4"},
]
_PLAYLISTS = [
    {"position": 1, "title": "Ambient"},
    {"position": 2, "title": "Zen"},
]
_TWO_TRACKS = QUEUE_JSON[:2]


def empty_library():
    return make_speaker(
        music_library=Library(empty=True),
        get_queue=lambda max_items=None: [],
        get_sonos_playlists=lambda complete_result=False: [],
    )


case("queue", "list_queue", make_speaker, with_current(QUEUE_JSON, 5))
case(
    "queue-paused",
    "list_queue",
    lambda: make_speaker(state="PAUSED_PLAYBACK"),
    with_current(QUEUE_JSON, 5),
)
case("queue-one", "list_queue 2", make_speaker, with_current(QUEUE_JSON[1:2], 5))
case("favourites", "list_favourites", make_speaker, _FAVOURITES)
case("radio-stations", "favourite_radio_stations", make_speaker, _FAVOURITES)
case("library-playlists", "list_library_playlists", make_speaker, _FAVOURITES)
case("playlists", "list_playlists", make_speaker, _PLAYLISTS)
case("playlist-tracks", "list_playlist_tracks Zen", make_speaker, _TWO_TRACKS)
case(
    "library-playlist-tracks",
    "list_library_playlist_tracks Radio",
    make_speaker,
    _TWO_TRACKS,
)
case(
    "all-playlist-tracks",
    "list_all_playlist_tracks",
    make_speaker,
    [
        {"playlist": "Zen", "tracks": _TWO_TRACKS},
        {"playlist": "Ambient", "tracks": _TWO_TRACKS},
    ],
)
case("search-tracks", "search_tracks a", make_speaker, _TWO_TRACKS)
case("search-albums", "search_albums a", make_speaker, ALBUMS_JSON)
case("search-artists", "search_artists Bach", make_speaker, ALBUMS_JSON)
case("albums", "list_albums", make_speaker, ALBUMS_JSON)
case(
    "artists",
    "list_artists",
    make_speaker,
    [{"position": 1, "name": "Bach"}, {"position": 2, "name": "Händel"}],
)
case(
    "tracks-in-album",
    "tracks_in_album a",
    make_speaker,
    [
        {"album": "Suites", "tracks": _TWO_TRACKS},
        {"album": "Partitas", "tracks": _TWO_TRACKS},
    ],
)
case("last-tracks", "last_search", make_speaker, _TWO_TRACKS, Results(QUEUE[:2]))
case("last-albums", "last_search", make_speaker, ALBUMS_JSON, Results(ALBUMS, "albums"))
case(
    "last-artist-search",
    "last_search",
    make_speaker,
    ALBUMS_JSON,
    Results(ALBUMS, "artists"),
)
case(
    "search-library",
    "search_library Bach",
    make_speaker,
    {"albums_by_artist": ALBUMS_JSON, "albums": ALBUMS_JSON, "tracks": _TWO_TRACKS},
)
case(
    "search-library-empty",
    "search_library x",
    empty_library,
    {"albums_by_artist": [], "albums": [], "tracks": []},
)
case("line-in", "line_in", make_speaker, {"line_in": False, "state": "PLAYING"})
for _action in [
    "list_queue",
    "list_favourites",
    "list_playlists",
    "list_all_playlist_tracks",
    "list_playlist_tracks",
    "search_tracks",
    "search_albums",
    "search_artists",
    "tracks_in_album",
    "list_albums",
    "list_artists",
    "libraries",
]:
    if _action == "list_playlist_tracks":
        case(
            "empty-playlist",
            "list_playlist_tracks Zen",
            lambda: make_speaker(music_library=Library(empty=True)),
            [],
        )
        continue
    _needs_name = _action.startswith("search") or _action == "tracks_in_album"
    case(
        "empty-" + _action,
        _action + (" x" if _needs_name else ""),
        empty_library,
        [],
    )

# The system
case("libraries", "libraries", make_speaker, ["//nas/a", "//nas/b"])
case("zones", "zones", home, ["Attic", "Gym", "Kitchen", "Study"])
case("all-zones", "all_zones", home, ["Attic", "Gym", "Kitchen", "Kitchen", "Study"])
case(
    "groups",
    "groups",
    home,
    [
        {"coordinator": "Gym", "members": ["Gym", "Attic", "Study"]},
        {"coordinator": "Kitchen", "members": ["Kitchen"]},
    ],
)
_GYM = ("Gym", "192.168.0.42")
_KITCHEN = ("Kitchen", "192.168.0.30")
case(
    "groupstatus-alone",
    "groupstatus",
    make_speaker,
    groupstatus_json(False, False, True, *_GYM),
)
case(
    "groupstatus-leader",
    "groupstatus",
    home,
    groupstatus_json(True, False, True, *_GYM),
)
case(
    "groupstatus-member",
    "groupstatus",
    lambda: home(1),
    groupstatus_json(True, False, False, *_GYM),
)
case(
    "groupstatus-bonded-leader",
    "groupstatus",
    lambda: home(3),
    groupstatus_json(False, True, True, *_KITCHEN),
)
case(
    "groupstatus-bonded",
    "groupstatus",
    lambda: home(4),
    groupstatus_json(False, True, False, *_KITCHEN),
)
case(
    "battery",
    "battery",
    make_speaker,
    {
        "health": "GREEN",
        "level": 98,
        "temperature": "NORMAL",
        "power_source": "BATTERY",
    },
)
case(
    "update-status",
    "update_status",
    make_speaker,
    {"installed_version": "85.0", "latest_version": "86.0", "update_available": True},
)
_INFO = dict(SPEAKER_INFO)
_INFO.update(
    volume=25,
    mute=False,
    title="Gavotte",
    player_name="Gym",
    ip_address="192.168.0.42",
    port=1400,
    household_id="Sonos_1",
    status_light=True,
    is_coordinator=True,
    grouped_or_paired=False,
    loudness=True,
    treble=3,
    bass=-2,
    cross_fade=False,
    state="PLAYING",
    balance=[100, 80],
    night_mode=True,
    is_soundbar=True,
    is_playing_line_in=False,
    is_playing_radio=False,
    is_playing_tv=False,
    is_visible=True,
    sub_gain=5,
)
case("reindex-full", "reindex full", make_speaker, "started")
case("info", "info", make_speaker, _INFO)
case("sysinfo", "sysinfo", home_with_problems, SYSINFO_JSON)
case("alarms", "alarms", alarm_home, ALARMS_JSON)
case("alarms-zone", "alarms_zone", alarm_home, ALARMS_JSON[:2])
case("no-alarms", "alarms", lambda: make_speaker(fake_alarms=[]), [])
case("no-alarm-specs", "alarms_spec", lambda: make_speaker(fake_alarms=[]), [])
_SPECS = [
    {
        "id": "3",
        "speaker": "Gym",
        "spec": "06:45,01:30,DAILY,on,Rock & Roll, etc,NORMAL,20,on",
    },
    {"id": "7", "speaker": "Gym", "spec": "07:30,_,DAILY,on,chime,NORMAL,20,off"},
    {"id": "12", "speaker": "Study", "spec": "07:30,_,DAILY,off,chime,NORMAL,20,off"},
]
case("alarm-specs", "alarms_spec", alarm_home, _SPECS)
case("alarm-specs-zone", "alarms_spec_zone", alarm_home, _SPECS[:2])

# What's playing
case("track", "track", playing(track_info()), now_playing_json())
case(
    "track-paused",
    "track",
    playing(track_info(), state="PAUSED_PLAYBACK"),
    now_playing_json(state="PAUSED_PLAYBACK"),
)
case(
    "track-title-from-metadata",
    "track",
    playing(UNTITLED),
    now_playing_json(),
)
case(
    "track-radio",
    "track",
    playing(RADIO, channel="Radio 4"),
    now_playing_json(
        type="radio",
        title="News",
        artist="BBC",
        album=None,
        channel="Radio 4",
        position=None,
        duration=None,
        elapsed=600,
        uri="x-sonosapi-stream:s1",
        radio_show=None,
    ),
)
case(
    "track-radio-untitled",
    "track",
    playing(UNTITLED_RADIO, channel="Radio 4"),
    now_playing_json(
        type="radio",
        title=None,
        artist="BBC",
        album=None,
        channel="Radio 4",
        position=None,
        duration=None,
        elapsed=600,
        uri="x-sonosapi-stream:s1",
        album_art=None,
        radio_show=None,
    ),
)
case(
    "track-podcast",
    "track",
    playing(PODCAST),
    now_playing_json(
        type="podcast",
        title="Episode 1",
        artist="Someone",
        album="Something",
        position=2,
        uri="x-sonos-http:p1",
        podcast="The Show",
        release_date="2026-12-01",
    ),
)
case(
    "track-audiobook",
    "track",
    playing(AUDIOBOOK, channel="The Book"),
    now_playing_json(
        type="audiobook",
        title="Chapter 1",
        artist="Author",
        album="Something",
        uri="x-sonos-http:b1",
        book="The Book",
        narrator="Reader",
    ),
)
case(
    "track-line-in",
    "track",
    playing(LINE_IN),
    now_playing_json(type="line_in", uri=None, **EMPTY),
)
case(
    "track-tv",
    "track",
    playing(TV),
    now_playing_json(type="tv", uri=TV["uri"], **EMPTY),
)
case(
    "track-idle",
    "track",
    playing(IDLE, state="STOPPED"),
    now_playing_json(state="STOPPED", type=None, uri=None, **EMPTY),
)
case(
    "track-local-file",
    "track",
    playing(LOCAL_FILE),
    now_playing_json(
        title="Bell", duration=None, uri="http://192.168.0.9:54000/Bell.ogg"
    ),
)
