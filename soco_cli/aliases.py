"""Manages aliases for use with the interactive shell."""

import logging
import pickle
import sys
import tempfile
from os import path, remove, replace
from typing import List, Tuple, Union

from soco_cli.config_dir import CONFIG_DIR, ensure_config_dir
from soco_cli.utils import read_text_lines

ALIAS_FILE = path.join(CONFIG_DIR, "aliases.pickle")


class AliasManager:
    def __init__(self):
        self._aliases = {}
        self.last_error = ""

    def create_alias(
        self, alias_name: str, alias_actions: Union[str, None]
    ) -> Union[Tuple[bool, bool], bool]:
        alias_name = alias_name.strip()
        if alias_actions:
            alias_actions = alias_actions.strip()
        if alias_actions in [None, ""]:
            return self.remove_alias(alias_name)
        if self._aliases.get(alias_name, None):
            new = False
        else:
            new = True
        logging.info("Adding alias '{}', new = {}".format(alias_name, new))
        self._aliases[alias_name] = alias_actions
        return True, new

    def action(self, alias_name: str) -> Union[str, None]:
        return self._aliases.get(alias_name, None)

    def remove_alias(self, alias_name: str) -> bool:
        alias_name = alias_name.strip()
        try:
            del self._aliases[alias_name]
            logging.info("Removing alias '{}'".format(alias_name))
            return True
        except KeyError:
            logging.info("Alias '{}' not found".format(alias_name))
            return False

    def alias_names(self) -> List[str]:
        return list(self._aliases.keys())

    def save_aliases(self) -> None:
        logging.info("Saving aliases")
        ensure_config_dir(CONFIG_DIR)
        data = pickle.dumps(self._aliases)
        # Replace the file in one step, so that it's never left incomplete. If
        # it's a symbolic link, replace the file that it links to.
        alias_file = path.realpath(ALIAS_FILE)
        descriptor, temporary = tempfile.mkstemp(
            dir=path.dirname(alias_file), prefix="aliases-"
        )
        try:
            with open(descriptor, "wb") as f:
                f.write(data)
            replace(temporary, alias_file)
        except BaseException:
            remove(temporary)
            raise

    def load_aliases(self) -> None:
        logging.info("Reading aliases")
        try:
            with open(ALIAS_FILE, "rb") as f:
                saved = pickle.load(f)
            if not isinstance(saved, dict):
                raise ValueError("not a set of aliases")
            self._aliases = saved
        except FileNotFoundError:
            logging.info("No saved aliases")
        except Exception as e:
            self._set_aside_alias_file(e)

    @staticmethod
    def _set_aside_alias_file(error: Exception) -> None:
        """Rename a file that can't be read, so that it isn't overwritten."""
        message = "Warning: can't read the saved aliases ({})".format(error)
        backup = ALIAS_FILE + ".unreadable"
        try:
            replace(ALIAS_FILE, backup)
            message += "; the file has been renamed to '{}'".format(backup)
        except OSError as e:
            logging.info("Failed to rename '{}': {}".format(ALIAS_FILE, e))
        print(message, file=sys.stderr, flush=True)

    def print_aliases(self) -> None:
        if len(self._aliases) == 0:
            print("No current aliases")
            return
        print()
        print(self._aliases_to_text())

    def save_aliases_to_file(self, filename: str) -> bool:
        """Returns False if this fails, with the reason in 'last_error'."""
        if not self._aliases:
            # Don't replace what could be the only copy of some aliases
            self.last_error = "there are no aliases to save"
            return False
        text = "# Soco-CLI Aliases File\n" + self._aliases_to_text(raw=True)
        try:
            with open(filename, "w", encoding="utf-8") as f:
                f.write(text)
        except Exception as e:
            self.last_error = str(e)
            return False
        return True

    def load_aliases_from_file(self, filename: str) -> bool:
        """
        Add the aliases in a file to the present ones, and save them. Returns
        False if this fails, with the reason in 'last_error'.
        """
        try:
            # Read all of the file before changing anything
            loaded = []
            for line in read_text_lines(filename):
                line = line.strip()
                if line == "" or line.startswith("#"):
                    continue
                name, separator, actions = line.partition("=")
                if separator == "" or name.strip() == "":
                    print("Malformed alias ... ignored")
                    print(line)
                    continue
                loaded.append((name, actions))
            if not loaded:
                self.last_error = "no aliases found in the file"
                return False
            for name, actions in loaded:
                self.create_alias(name, actions)
            self.save_aliases()
        except Exception as e:
            self.last_error = str(e)
            return False
        return True

    def _aliases_to_text(self, raw: bool = False) -> str:
        output = ""
        max_alias = len(max(self._aliases.keys(), key=len))
        for alias_name in sorted(self._aliases.keys()):
            if raw:
                output = output + alias_name + " = " + self._aliases[alias_name] + "\n"
            else:
                output = (
                    output
                    + "  "
                    + alias_name.ljust(max_alias)
                    + " = "
                    + self._aliases[alias_name]
                    + "\n"
                )
        return output
