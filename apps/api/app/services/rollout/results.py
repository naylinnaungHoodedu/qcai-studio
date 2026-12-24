"""Strict packet decoding for offline rollout evidence. No environment or filesystem access."""

import json
import math

from app.services.rollout.rollback_freeze import unique_fields


PACKET_LIMIT = 64 * 1024 * 1024


def _finite_number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def decode_packet(data):
    """Decode one bounded UTF-8 packet, including byte-order marks from Windows producers."""
    if isinstance(data, str):  # In-process callers may supply a text stream.
        data = data.encode("utf-8")
    if not isinstance(data, bytes) or len(data) > PACKET_LIMIT:
        raise ValueError("invalid packet size")
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_fields,
                      parse_float=_finite_number, parse_constant=_finite_number)


def duplicate_option(arguments):
    """Each long option occurs once at most, including the --name=value spelling."""
    names = [part.partition("=")[0] for part in arguments if part.startswith("--")]
    return len(set(names)) != len(names)
