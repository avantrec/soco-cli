"""Implements an HTTP API server for SoCo-CLI commands."""

from sys import version_info

if version_info.major == 3 and version_info.minor < 7:
    print("HTTP API Server requires Python 3.7 or above")
    exit(1)

import argparse
import json
import logging
import shlex
import sys
from contextlib import asynccontextmanager
from io import TextIOWrapper
from os import environ, scandir
from os.path import abspath
from subprocess import STDOUT, CalledProcessError, Popen, check_output
from sys import exit
from threading import Lock
from typing import (  # noqa: F401
    Any,
    AsyncIterator,
    Dict,
    List,
    Mapping,
    Optional,
    Tuple,
)
from urllib.parse import unquote

import uvicorn  # type: ignore
from fastapi import FastAPI, Query, Request

from soco_cli.__init__ import __version__ as version  # type: ignore
from soco_cli.api import get_all_speaker_names
from soco_cli.api import get_soco_object as get_speaker
from soco_cli.api import rescan_speakers
from soco_cli.api import run_command as sc_run
from soco_cli.api import use_local_speakers
from soco_cli.async_ops import ActiveAsyncOps
from soco_cli.json_output import refused_message
from soco_cli.macros import (
    MAX_ARGUMENTS,
    load_macros,
    quote_if_contains_space,
    substitute_speaker_ips,
    substitute_variables,
)
from soco_cli.play_local_file import is_supported_type
from soco_cli.speakers import Speakers, speaker_address
from soco_cli.utils import version as print_version

# Globals
USE_LOCAL = False
HOST = "0.0.0.0"  # All network interfaces
PORT = 8000
INFO = "SoCo-CLI HTTP API Server v" + version
PREFIX = "SoCo-CLI: "
PREFIX_MACRO = PREFIX + "Macro: "
MACROS: Dict[str, str] = {}
MACRO_FILE = ""
ASYNC_PREFIX = "async_"

# The actions whose first parameter is an audio or M3U file, by all their names
FILE_ACTIONS = frozenset([
    "announce",
    "announce_all",
    "play_file",
    "play_local_file",
    "play_local_m3u",
    "play_m3u",
])

# The other actions whose first parameter is a directory or a URL
PATH_ACTIONS = frozenset([
    "add_library_share",
    "add_sharelink_to_favorites",
    "add_sharelink_to_favourites",
    "add_sharelink_to_queue",
    "add_uri_to_queue",
    "asltf",
    "auq",
    "play_cd",
    "play_dir",
    "play_directory",
    "play_sharelink",
    "play_uri",
    "pu",
    "sharelink",
    "uri",
])

# The '?json=true' option, for the action endpoints
JSON_OPTION = Query(
    False, alias="json", description="Return the result as data, instead of as text"
)

# Gets used with the local speaker list only
SPEAKER_LIST = Speakers(network_timeout=1.0)


ASYNC_OPS = ActiveAsyncOps()

# Requests run on several threads, so stopping one process and starting another
# must be done together
ASYNC_LOCK = Lock()


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    """
    Stop the background processes when the server stops. They don't receive its
    signal if it isn't from a terminal, e.g., if it's from a service manager.
    """
    yield
    with ASYNC_LOCK:
        count = ASYNC_OPS.stop_all_processes()
    if count:
        message = "Stopped {} background process(es)".format(count)
        # The server can exit without flushing its output
        print(PREFIX + message, flush=True)


sc_app = FastAPI(
    lifespan=_lifespan,
    title="SoCo-CLI HTTP API Server",
    description="**Use this interface to review and test SoCo-CLI's HTTP API**",
    version=version,
    contact={"name": "Avantrec Ltd", "url": "https://github.com/avantrec/soco-cli"},
    license_info={
        "name": "Apache 2.0",
        "url": "https://www.apache.org/licenses/LICENSE-2.0.html",
    },
)


def _sonos_argv(
    parameters: List[str], options: Optional[List[str]] = None
) -> List[str]:
    """
    The command to run 'sonos' in a subprocess. It uses this installation,
    because 'sonos' might not be on the PATH, e.g., when run as a service.

    Parameters can come from a request, so they follow '--'. None of them can
    then be taken as an option, some of which write files. '--no-env' ignores
    $SPKR, because the parameters include the speaker.
    """
    return (
        [sys.executable, "-m", "soco_cli", "--no-env"]
        + (options or [])
        + ["--"]
        + parameters
    )


def _sonos_environment(captured: bool = False) -> Dict[str, str]:
    """
    The environment variables for a 'sonos' command. Its output must never fail
    because of its encoding, and the output that's returned is always UTF-8.
    """
    environment = dict(environ)
    if captured:
        environment["PYTHONIOENCODING"] = "utf-8:backslashreplace"
    else:
        environment.setdefault("PYTHONIOENCODING", ":backslashreplace")
    return environment


def _allow_any_output() -> None:
    """
    Escape any characters that the server's output can't show, e.g., on Windows
    if it goes to a file. Otherwise, printing them makes a request fail.
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")


def _count_options(macro: str) -> int:
    """
    The number of options at the start of a macro's definition. They don't come
    from a request, so they can be used.
    """
    count = 0
    for element in shlex.split(macro):
        if not element.startswith("-"):
            break
        count += 1
    return count


def command_core(
    speaker: str,
    action: str,
    *args: str,
    use_local: bool = False,
    json_output: bool = False,
) -> Dict:
    # Both the lookup and 'player_name' can query the speaker over the
    # network. If the speaker can't be reached, return an error result rather
    # than letting the exception become an HTTP 500. The speaker name is then
    # kept as given in the request.
    try:
        device, error_msg = get_speaker(speaker, use_local_speaker_list=use_local)
        if device:
            speaker = device.player_name or speaker
    except Exception as e:
        device = None
        error_msg = "Error: {}".format(e)

    result = None  # type: Any
    if device:
        if json_output and action.startswith(ASYNC_PREFIX):
            exit_code = 1
            error_msg = "Error: " + refused_message(action)
        elif not action.startswith(ASYNC_PREFIX):
            exit_code, result, error_msg = sc_run(
                device,
                action,
                *args,
                use_local_speaker_list=use_local,
                json_output=json_output,
            )
            if json_output:
                result = json.loads(result)["result"] if result else None
        else:
            action = action[len(ASYNC_PREFIX) :]
            try:
                address = speaker_address(device)
                argv = _sonos_argv(
                    [address, action, *args], options=["-l"] if use_local else []
                )
                with ASYNC_LOCK:
                    ASYNC_OPS.stop_async_process(address)
                    proc = Popen(argv, env=_sonos_environment())
                    ASYNC_OPS.add_async_pid(address, proc.pid, proc)
                exit_code = 0
                error_msg = ""
                result = ""
            except Exception as e:
                exit_code = 1
                error_msg = str(e)
                result = ""
    else:
        exit_code = 1
        result = None if json_output else ""

    # Quote speaker names & arguments containing spaces
    if " " in speaker:
        quoted_speaker = '"' + speaker + '"'
    else:
        quoted_speaker = speaker
    new_args = []
    for i in range(len(args)):
        if " " in args[i]:
            new_args.append('"' + args[i] + '"')
        else:
            new_args.append(args[i])

    # Print the equivalent 'sonos' command and exit code in one write() call,
    # including the newline, so that lines from concurrent requests don't mix.
    # (print() writes the text and the newline in separate calls.)
    program = "sonos --json" if json_output else "sonos"
    if len(new_args) != 0:
        arguments = " ".join(new_args).rstrip()
        command = "{} {} {} {}".format(program, quoted_speaker, action, arguments)
    else:
        command = "{} {} {}".format(program, quoted_speaker, action)
    if exit_code == 0:
        status = "exit code = {}".format(exit_code)
    else:
        status = "exit code = {} [{}]".format(exit_code, error_msg)
    sys.stdout.write(PREFIX + "Command = '{}', {}\n".format(command, status))

    return {
        "speaker": speaker,
        "action": action,
        "args": args,
        "exit_code": exit_code,
        "result": result,
        "error_msg": error_msg,
    }


@sc_app.get("/")
def root() -> Dict:
    return {"info": INFO}


@sc_app.get("/speakers")
def speakers() -> Dict:
    try:
        if USE_LOCAL:
            speakers = SPEAKER_LIST.get_all_speaker_names()
        else:
            speakers = get_all_speaker_names()
    except Exception as e:  # E.g., no network connection
        print(PREFIX + "Listing speakers failed: {}".format(e))
        return {"speakers": [], "error_msg": "Error: {}".format(e)}
    print(PREFIX + "Speakers: {}".format(speakers))
    return {"speakers": speakers}


def _discover_local_speakers() -> None:
    SPEAKER_LIST.discover()
    if SPEAKER_LIST.save():
        print(PREFIX + "Saved new local speaker list")
    # Actions must use the same list
    use_local_speakers(SPEAKER_LIST)


@sc_app.get("/rediscover")
def rediscover() -> Dict:
    try:
        if USE_LOCAL:
            _discover_local_speakers()
            speakers = SPEAKER_LIST.get_all_speaker_names()
        else:
            rescan_speakers(timeout=2.0)
            speakers = get_all_speaker_names()
    except Exception as e:  # E.g., no network connection
        print(PREFIX + "Discovery failed: {}".format(e))
        return {"speakers_discovered": [], "error_msg": "Error: {}".format(e)}
    print(PREFIX + "Speakers (re)discovered: {}".format(speakers))
    return {"speakers_discovered": speakers}


@sc_app.get("/list_audio_files/{directory:path}")
def list_audio_files(directory: str) -> List[str]:
    tracks = []
    try:
        with scandir(directory) as files:
            for file in files:
                if is_supported_type(file.name):
                    # The name might not be valid UTF-8
                    name = file.name.encode("utf-8", "surrogateescape")
                    tracks.append(name.decode("utf-8", "replace"))
    except (OSError, ValueError) as e:
        # Not found, not a directory, not readable, or not a valid name
        print(PREFIX + "Can't list audio files: {}".format(e))
    return tracks


# Deprecated
@sc_app.get("/macros", include_in_schema=False)
def macros() -> Dict:
    return MACROS


@sc_app.get("/macros/list")
def macros_list() -> Dict:
    return MACROS


@sc_app.get("/macros/reload")
def macros_reload() -> Dict:
    macros = {}  # type: Dict[str, str]
    if not _load_macros(macros, filename=MACRO_FILE):
        # Keep the present macros
        return {
            **MACROS,
            "error_msg": "Error: can't load macros from '{}'".format(MACRO_FILE),
        }
    # Requests on other threads can be using the macros, so don't clear them
    MACROS.update(macros)
    for name in set(MACROS) - set(macros):
        del MACROS[name]
    return MACROS


@sc_app.get("/cancel_async")
def cancel_async() -> Dict:
    with ASYNC_LOCK:
        count = ASYNC_OPS.stop_all_processes()
    return {"cancelled": count}


def _run_macro(request: Request) -> Dict:
    # The URL is '/macro/name/arguments'
    _, macro_name, *args = _url_parts(request.scope)
    if args and args[-1] == "":  # A trailing slash
        args.pop()
    command, result, exit_code = _process_macro(macro_name, *args)
    return {"command": command, "result": result, "exit_code": exit_code}


# As for actions, the arguments are taken from the undecoded URL, and the separate
# endpoints are for the documentation at '/docs'.
@sc_app.get("/macro/{macro_name}")
def run_macro(macro_name: str, request: Request) -> Dict:
    return _run_macro(request)


@sc_app.get("/macro/{macro_name}/{arg_1}")
def run_macro_1(macro_name: str, arg_1: str, request: Request) -> Dict:
    return _run_macro(request)


@sc_app.get("/macro/{macro_name}/{arg_1}/{arg_2}")
def run_macro_2(macro_name: str, arg_1: str, arg_2: str, request: Request) -> Dict:
    return _run_macro(request)


@sc_app.get("/macro/{macro_name}/{arg_1}/{arg_2}/{arg_3}")
def run_macro_3(
    macro_name: str, arg_1: str, arg_2: str, arg_3: str, request: Request
) -> Dict:
    return _run_macro(request)


@sc_app.get("/macro/{macro_name}/{arg_1}/{arg_2}/{arg_3}/{arg_4}")
def run_macro_4(
    macro_name: str, arg_1: str, arg_2: str, arg_3: str, arg_4: str, request: Request
) -> Dict:
    return _run_macro(request)


@sc_app.get("/macro/{macro_name}/{arg_1}/{arg_2}/{arg_3}/{arg_4}/{arg_5}")
def run_macro_5(
    macro_name: str,
    arg_1: str,
    arg_2: str,
    arg_3: str,
    arg_4: str,
    arg_5: str,
    request: Request,
) -> Dict:
    return _run_macro(request)


@sc_app.get("/macro/{macro_name}/{arg_1}/{arg_2}/{arg_3}/{arg_4}/{arg_5}/{arg_6}")
def run_macro_6(
    macro_name: str,
    arg_1: str,
    arg_2: str,
    arg_3: str,
    arg_4: str,
    arg_5: str,
    arg_6: str,
    request: Request,
) -> Dict:
    return _run_macro(request)


@sc_app.get(
    "/macro/{macro_name}/{arg_1}/{arg_2}/{arg_3}/{arg_4}/{arg_5}/{arg_6}/{arg_7}"
)
def run_macro_7(
    macro_name: str,
    arg_1: str,
    arg_2: str,
    arg_3: str,
    arg_4: str,
    arg_5: str,
    arg_6: str,
    arg_7: str,
    request: Request,
) -> Dict:
    return _run_macro(request)


@sc_app.get(
    "/macro/{macro_name}/{arg_1}/{arg_2}/{arg_3}/{arg_4}/{arg_5}/{arg_6}/{arg_7}/{arg_8}"
)
def run_macro_8(
    macro_name: str,
    arg_1: str,
    arg_2: str,
    arg_3: str,
    arg_4: str,
    arg_5: str,
    arg_6: str,
    arg_7: str,
    arg_8: str,
    request: Request,
) -> Dict:
    return _run_macro(request)


@sc_app.get(
    "/macro/{macro_name}/{arg_1}/{arg_2}/{arg_3}/{arg_4}/{arg_5}/{arg_6}/{arg_7}/{arg_8}/{arg_9}"
)
def run_macro_9(
    macro_name: str,
    arg_1: str,
    arg_2: str,
    arg_3: str,
    arg_4: str,
    arg_5: str,
    arg_6: str,
    arg_7: str,
    arg_8: str,
    arg_9: str,
    request: Request,
) -> Dict:
    return _run_macro(request)


@sc_app.get(
    "/macro/{macro_name}/{arg_1}/{arg_2}/{arg_3}/{arg_4}"
    "/{arg_5}/{arg_6}/{arg_7}/{arg_8}/{arg_9}/{arg_10}"
)
def run_macro_10(
    macro_name: str,
    arg_1: str,
    arg_2: str,
    arg_3: str,
    arg_4: str,
    arg_5: str,
    arg_6: str,
    arg_7: str,
    arg_8: str,
    arg_9: str,
    arg_10: str,
    request: Request,
) -> Dict:
    return _run_macro(request)


@sc_app.get(
    "/macro/{macro_name}/{arg_1}/{arg_2}/{arg_3}/{arg_4}"
    "/{arg_5}/{arg_6}/{arg_7}/{arg_8}/{arg_9}/{arg_10}/{arg_11}"
)
def run_macro_11(
    macro_name: str,
    arg_1: str,
    arg_2: str,
    arg_3: str,
    arg_4: str,
    arg_5: str,
    arg_6: str,
    arg_7: str,
    arg_8: str,
    arg_9: str,
    arg_10: str,
    arg_11: str,
    request: Request,
) -> Dict:
    return _run_macro(request)


@sc_app.get(
    "/macro/{macro_name}/{arg_1}/{arg_2}/{arg_3}/{arg_4}"
    "/{arg_5}/{arg_6}/{arg_7}/{arg_8}/{arg_9}/{arg_10}/{arg_11}/{arg_12}"
)
def run_macro_12(
    macro_name: str,
    arg_1: str,
    arg_2: str,
    arg_3: str,
    arg_4: str,
    arg_5: str,
    arg_6: str,
    arg_7: str,
    arg_8: str,
    arg_9: str,
    arg_10: str,
    arg_11: str,
    arg_12: str,
    request: Request,
) -> Dict:
    return _run_macro(request)


@sc_app.get("/macro/{macro_name}/{args:path}", include_in_schema=False)
def run_macro_any(macro_name: str, args: str, request: Request) -> Dict:
    """
    Handle a trailing slash, and too many arguments.
    """
    return _run_macro(request)


def _url_parts(scope: Mapping[str, Any]) -> List[str]:
    """
    The parts of a request's URL, given its ASGI scope.

    '%2F' is a slash within a part. This needs the undecoded URL, in which it
    still differs from the slashes between the parts.
    """
    raw_path = scope.get("raw_path")
    if not raw_path:
        return scope["path"].split("/")[1:]
    # Some test clients include the query
    path = raw_path.decode("latin-1").split("?")[0]
    return [unquote(part) for part in path.split("/")[1:]]


def _link_query(scope: Mapping[str, Any]) -> str:
    """
    The part of a link that follows '?', if the link wasn't encoded. The '?json='
    option isn't part of it.
    """
    query = scope.get("query_string", b"").decode("latin-1")
    parts = [part for part in query.split("&") if part.split("=")[0] != "json"]
    return "?" + "&".join(parts) if any(parts) else ""


def _split_parameters(action: str, scope: Mapping[str, Any]) -> List[str]:
    """
    Get an action's parameters from the URL of a request, given its ASGI scope.

    Each part of the URL is a parameter, and '%2F' is a slash within one.

    The actions that take a path or a URL also accept one with plain slashes.
    Its parts are joined, except for a parameter that follows a filename.
    """
    # The URL is '/speaker/action/parameters'
    parameters = _url_parts(scope)[2:]

    if action.startswith(ASYNC_PREFIX):
        action = action[len(ASYNC_PREFIX) :]
    if parameters and parameters[-1] == "":
        # A trailing slash is only part of a directory or URL with plain slashes
        if action not in PATH_ACTIONS or len(parameters) < 2 or "/" in parameters[0]:
            parameters.pop()
    if len(parameters) < 2 or action not in FILE_ACTIONS | PATH_ACTIONS:
        return parameters
    if "/" in parameters[0]:
        # The path is encoded, so it's complete
        return parameters

    last = parameters[-1]
    if action in FILE_ACTIONS and (
        last == "_end_on_pause_"
        or ("." not in last and _is_audio_or_m3u_file(parameters[-2]))
    ):
        return ["/".join(parameters[:-1]), last]
    path = "/".join(parameters)
    return [path + _link_query(scope) if "://" in path else path]


def _is_audio_or_m3u_file(name: str) -> bool:
    return is_supported_type(name) or name.lower().endswith((".m3u", ".m3u8"))


def _run_action(request: Request, json_output: bool) -> Dict:
    speaker, action = _url_parts(request.scope)[:2]
    return command_core(
        speaker,
        action,
        *_split_parameters(action, request.scope),
        use_local=USE_LOCAL,
        json_output=json_output,
    )


# Everything is taken from the undecoded URL, whichever of these endpoints
# matches. The separate endpoints are for the documentation at '/docs'.
@sc_app.get("/{speaker}/{action}")
def action_0(
    speaker: str, action: str, request: Request, json_output: bool = JSON_OPTION
) -> Dict:
    return _run_action(request, json_output)


@sc_app.get("/{speaker}/{action}/{arg_1}")
def action_1(
    speaker: str,
    action: str,
    arg_1: str,
    request: Request,
    json_output: bool = JSON_OPTION,
) -> Dict:
    return _run_action(request, json_output)


@sc_app.get("/{speaker}/{action}/{arg_1}/{arg_2}")
def action_2(
    speaker: str,
    action: str,
    arg_1: str,
    arg_2: str,
    request: Request,
    json_output: bool = JSON_OPTION,
) -> Dict:
    return _run_action(request, json_output)


@sc_app.get("/{speaker}/{action}/{arg_1}/{arg_2}/{arg_3}")
def action_3(
    speaker: str,
    action: str,
    arg_1: str,
    arg_2: str,
    arg_3: str,
    request: Request,
    json_output: bool = JSON_OPTION,
) -> Dict:
    return _run_action(request, json_output)


@sc_app.get("/{speaker}/{action}/{args:path}")
def action_any(
    speaker: str,
    action: str,
    args: str,
    request: Request,
    json_output: bool = JSON_OPTION,
) -> Dict:
    """
    Handle more parameters, and paths and URLs with plain slashes.
    """
    return _run_action(request, json_output)


def args_processor() -> None:
    parser = argparse.ArgumentParser(
        prog="sonos-http-api-server",
        usage="%(prog)s",
        description=INFO,
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help=(
            "The IP address or hostname on which to listen: use 127.0.0.1 to only"
            " accept requests from this computer (default: %(default)s, which accepts"
            " requests from anywhere on the network)"
        ),
    )
    parser.add_argument(
        "--port",
        "-p",
        type=int,
        help="The port on which to listen",
    )
    parser.add_argument(
        "--version",
        "-v",
        action="store_true",
        default=False,
        help="Print the SoCo-CLI and SoCo versions, and exit",
    )
    parser.add_argument(
        "--macros",
        "-m",
        type=str,
        default="macros.txt",
        help="The file containing the local macros",
    )
    parser.add_argument(
        "--use-local-speaker-list",
        "-l",
        action="store_true",
        default=False,
        help="Use the local speaker list instead of SoCo discovery",
    )
    parser.add_argument(
        "--subnets",
        type=str,
        help="Only with '-l': specify the networks or IP addresses to search",
    )

    args = parser.parse_args()

    if args.version:
        print_version()
        exit(0)

    global HOST
    HOST = args.host

    global PORT
    if args.port is not None:
        PORT = args.port

    global USE_LOCAL
    USE_LOCAL = args.use_local_speaker_list
    if USE_LOCAL and args.subnets is not None:
        subnets = args.subnets.split(",")
        SPEAKER_LIST.set_subnets_no_check(subnets)
        print(PREFIX + "/rediscover will use subnets = {}".format(subnets))
    if not USE_LOCAL and args.subnets is not None:
        print(PREFIX + "Option '--subnets' ignored; only valid with local cache")

    global MACRO_FILE
    MACRO_FILE = abspath(args.macros)


def main() -> None:
    _allow_any_output()
    args_processor()
    print(PREFIX + "Starting " + INFO)

    # The server doesn't configure logging. Give the root logger a handler now,
    # so that logging doesn't create a default stderr handler during the first
    # speaker lookup, while stderr is captured: that handler would keep the
    # capture proxy, and warnings logged during later commands would go into
    # their 'error_msg'.
    logging.getLogger().addHandler(logging.NullHandler())

    # Load local macros
    _load_macros(MACROS, filename=MACRO_FILE)

    try:
        print(PREFIX + "Loading speakers ... ", end="", flush=True)
        if USE_LOCAL:
            try:
                if SPEAKER_LIST.load():
                    use_local_speakers(SPEAKER_LIST)
                else:
                    print("no local speaker list ... discovering", flush=True)
                    _discover_local_speakers()
                print(SPEAKER_LIST.get_all_speaker_names())
            except Exception as e:
                print(PREFIX + "Discovery failed: {}: try '/rediscover'".format(e))
        else:
            try:
                # This forces speaker discovery
                # For some reason, using 'get_all_speakers()' generates Uvicorn errors
                get_speaker("", USE_LOCAL)
                print(get_all_speaker_names())
            except:
                print(PREFIX + "Discovery failed: try '/rediscover'")

        # Start the server
        try:
            uvicorn.run(sc_app, host=HOST, use_colors=False, port=PORT)
        except KeyboardInterrupt:
            pass
        print(PREFIX + INFO + " stopped")
        exit(0)

    except Exception as error:
        print("Error: {}".format(error))
        exit(1)


def _process_macro(macro_name: str, *args) -> Tuple[str, str, int]:
    """
    Run a macro. Returns the command line, its output, and its exit code. For an
    async macro, the exit code is whether it started.
    """
    # Check for async prefix
    is_async = macro_name.startswith(ASYNC_PREFIX)
    if is_async:
        macro_name = macro_name[len(ASYNC_PREFIX) :]

    # Look up the macro
    try:
        macro = _lookup_macro(macro_name)
        print(PREFIX_MACRO + "Processing macro '{}' = '{}'".format(macro_name, macro))
    except KeyError:
        print(PREFIX_MACRO + "macro '{}' not found".format(macro_name))
        return "", "Error: macro '{}' not found".format(macro_name), 1

    if len(args) > MAX_ARGUMENTS:
        error = "Error: macros take up to {} arguments".format(MAX_ARGUMENTS)
        print(PREFIX_MACRO + error)
        return "", error, 1

    # Substitute variable arguments
    try:
        sonos_command_line = _substitute_variables(macro, args)
        option_count = _count_options(macro)
    except ValueError as e:  # E.g., an unbalanced quote
        print(PREFIX_MACRO + "Macro '{}' is invalid: {}".format(macro_name, e))
        return "", "Error: macro '{}' is invalid: {}".format(macro_name, e), 1

    # Finalise the command line
    if USE_LOCAL:
        option_count += 1  # For '-l'
        sonos_command_line = "sonos -l " + sonos_command_line
    else:
        # Substitute speaker names for IP addresses, for efficiency
        sonos_command_line = _substitute_speaker_ips(sonos_command_line)
        sonos_command_line = "sonos " + sonos_command_line
    elements = shlex.split(sonos_command_line)[1:]
    argv = _sonos_argv(elements[option_count:], options=elements[:option_count])

    # Execute the command
    if is_async:
        print(
            PREFIX_MACRO
            + "Executing async: '"
            + sonos_command_line
            + "' in a background subprocess"
        )
        try:
            with ASYNC_LOCK:
                proc = Popen(argv, env=_sonos_environment())
                ASYNC_OPS.add_pid(proc.pid, proc)
            print(PREFIX_MACRO + "Async macro started with PID {}".format(proc.pid))
            return sonos_command_line, "", 0
        except Exception as e:
            print(PREFIX_MACRO + "Async macro failed: {}".format(e))
            return sonos_command_line, "Error: {}".format(e), 1
    else:
        print(PREFIX_MACRO + "Executing: '" + sonos_command_line + "' in a subprocess")
        try:
            output = check_output(
                argv, stderr=STDOUT, env=_sonos_environment(captured=True)
            )
            print(PREFIX_MACRO + "Exit code = 0")
            return sonos_command_line, output.decode("utf-8", "replace").rstrip(), 0
        except CalledProcessError as exc:
            error = exc.output.decode("utf-8", "replace").rstrip().replace("\n", "; ")
            print(PREFIX_MACRO + "Exit code = {} [{}]".format(exc.returncode, error))
            return sonos_command_line, error, exc.returncode
        except Exception as e:
            print(PREFIX_MACRO + "Macro failed: {}".format(e))
            return sonos_command_line, "Error: {}".format(e), 1


def _lookup_macro(macro_name: str) -> str:
    return MACROS[macro_name]


def _substitute_variables(macro: str, args: Tuple) -> str:
    return substitute_variables(macro, args)


def _substitute_speaker_ips(macro: str, use_local: bool = False) -> str:
    return substitute_speaker_ips(macro, use_local, get_speaker=get_speaker)


def _load_macros(macros: dict, filename: str) -> bool:
    return load_macros(macros, filename)


def _quote_if_contains_space(text: str) -> str:
    return quote_if_contains_space(text)


if __name__ == "__main__":
    main()
