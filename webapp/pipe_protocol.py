"""Small, bounded binary frames between the browser service and its worker."""

import struct

HEADER = struct.Struct("<BI")
CONTROL = 0
AUDIO = 1
MAX_PAYLOAD = 1 << 20
PACKET_BYTES = 2_560


def frame(kind: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("Invalid worker frame size")
    return HEADER.pack(kind, len(payload)) + payload


def unpack_header(data: bytes) -> tuple[int, int]:
    kind, size = HEADER.unpack(data)
    if kind not in (CONTROL, AUDIO) or size > MAX_PAYLOAD:
        raise ValueError("Invalid worker frame")
    return kind, size
