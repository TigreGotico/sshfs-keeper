"""Quoting and checks for values that become arguments of ssh, sshfs, rsync, scp, rclone and lsyncd."""

import re

_OPTION_LIKE = re.compile(r"-|[^/:]*@-[^/:]*:")


def check_operand(value: str) -> str:
    """Return *value*, a local path or ``user@host:path``, when no tool can read it as an option.

    rsync and scp pass the host to ssh as an argument of its own, so the part after ``@`` counts too.

    Raises:
        ValueError: When the path, the user or the host starts with ``-``.
    """
    if _OPTION_LIKE.match(value):
        raise ValueError(f"{value!r}: a path, user or host must not start with '-' (write ./-name for a local path)")
    return value


def quote_rsh(value: str) -> str:
    """Quote *value* for the rsync ``-e`` string, where a doubled quote is a literal quote."""
    if re.fullmatch(r"[\w@%+=:,./~-]+", value):
        return value
    return "'" + value.replace("'", "''") + "'"


def quote_fuse_option(value: str) -> str:
    r"""Escape *value* for a comma-separated ``-o`` list of sshfs."""
    return value.replace("\\", "\\\\").replace(",", "\\,")


def quote_rclone(value: str) -> str:
    """Quote *value* for an rclone connection string, where a doubled quote is a literal quote."""
    if re.fullmatch(r"[\w.-]+", value):
        return value
    return '"' + value.replace('"', '""') + '"'


def quote_lua(value: str) -> str:
    """Return *value* as a Lua string literal."""
    escapes = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\0": "\\0"}
    return '"' + "".join(escapes.get(c, c) for c in value) + '"'
