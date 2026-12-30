"""Readline completion for AstroWeave's interactive terminal."""

from argparse import _SubParsersAction
import os
from pathlib import Path
import re
import shlex

from .cli import split_command


FILE_OPTIONS = {"--config", "--output", "--index", "--log", "--targets-file"}
FILE_COMMANDS = {"solve", "sync", "polar", "output", "load", "run", "check", "show", "report", "import"}


def file_matches(text):
    if os.name == "nt":
        text = text.replace("\\", "/")
    prefix = str(Path(text).expanduser()) if text.startswith("~/") else text
    if text.endswith("/") and not prefix.endswith("/"):
        prefix += "/"
    directory, _, stem = prefix.rpartition("/")
    parent = Path((directory or "/") if "/" in prefix else ".").expanduser()
    base = directory + "/" if "/" in prefix else ""
    try:
        entries = sorted(parent.iterdir())
    except OSError:
        return []
    matches = []
    for entry in entries:
        if entry.name.startswith(stem) and (stem.startswith(".") or not entry.name.startswith(".")):
            value = base + entry.name
            suffix = "/" if entry.is_dir() else " "
            if os.name == "nt":
                matches.append(shlex.quote(value + "/") if suffix == "/" else shlex.quote(value) + suffix)
            else:
                escaped = re.sub(r"[^\w./@%+=:,-]", lambda match: "\\" + match[0], value)
                matches.append(escaped + suffix)
    return matches


def completion_choices(root, line_before_text, text):
    try:
        words = split_command(line_before_text)
    except ValueError:
        return []
    if words and (words[0] == "astrow" or (os.name == "nt" and words[0].lower() == "astrow.exe")):
        words.pop(0)
    if words and words[0] == "help":
        words.pop(0)
    parser = root
    position = []
    option = None
    command = None
    for word in words:
        if option is not None:
            option = None
            continue
        subcommands = next((action.choices for action in parser._actions
                            if isinstance(action, _SubParsersAction)), {})
        if word in subcommands:
            parser, command = subcommands[word], word
            position = []
        elif word.startswith("-"):
            option = next((a for a in parser._actions
                           if word in a.option_strings and a.nargs != 0), None)
        else:
            position.append(word)
    if option is not None:
        if "--driver" in option.option_strings:
            from .components import DRIVERS

            return sorted(d.key + " " for d in DRIVERS if not d.tool and d.key.startswith(text))
        if option.choices:
            return [str(value) + " " for value in option.choices if str(value).startswith(text)]
        if FILE_OPTIONS.intersection(option.option_strings):
            return file_matches(text)
        return []
    if text.startswith("-"):
        return sorted({flag + " " for action in parser._actions
                       for flag in action.option_strings if flag.startswith(text)})
    subcommands = next((action.choices for action in parser._actions
                        if isinstance(action, _SubParsersAction)), {})
    if subcommands:
        names = list(subcommands)
        if parser is root:
            names.append("help")
        return sorted(name + " " for name in names if name.startswith(text))
    positionals = [a for a in parser._actions if not a.option_strings]
    if len(position) < len(positionals):
        current = positionals[len(position)]
        if current.choices:
            return [str(value) + " " for value in current.choices if str(value).startswith(text)]
        if command in FILE_COMMANDS:
            return file_matches(text)
    elif command == "polar":
        return file_matches(text)
    return []


def pending_word(line):
    start, content, quote, escaped = 0, [], None, False
    for index, char in enumerate(line):
        if escaped:
            content.append(char)
            escaped = False
        elif char == "\\" and quote != "'" and os.name != "nt":
            escaped = True
        elif char == quote:
            quote = None
        elif quote:
            content.append(char)
        elif char in ("'", '"'):
            quote = char
        elif char.isspace():
            start = index + 1
            content.clear()
        else:
            content.append(char)
    return start, "".join(content)


def setup_completion(parser):
    import readline

    readline.set_completer_delims(" \t\n")
    matches = []

    def complete(_text, state):
        if state == 0:
            line = readline.get_line_buffer()[:readline.get_endidx()]
            start, word = pending_word(line)
            kept = line[start:readline.get_begidx()]
            choices = completion_choices(parser, line[:start], word)
            matches[:] = [item[len(kept):] for item in choices if item.startswith(kept)]
        return matches[state] if state < len(matches) else None

    readline.set_completer(complete)
    binding = "bind ^I rl_complete" if "libedit" in (readline.__doc__ or "") else "tab: complete"
    readline.parse_and_bind(binding)
