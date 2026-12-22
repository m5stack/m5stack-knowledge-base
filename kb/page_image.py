"""The page-image envelope shared by the server and the read-only client."""

MAX_FRAME = 8 * 1024**2
MAX_EDGE = 3072


def valid_frame(data, width, height):
    # One lossless RGB chunk. No animation, EXIF, profiles, or other subchunks.
    # See https://developers.google.com/speed/webp/docs/webp_lossless_bitstream_specification
    if not 26 <= len(data) <= MAX_FRAME or min(width, height) < 1 or max(width, height) > MAX_EDGE:
        return False
    chunk = int.from_bytes(data[16:20], "little")
    dimensions = int.from_bytes(data[21:25], "little")
    return (
        data[:4] == b"RIFF"
        and int.from_bytes(data[4:8], "little") == len(data) - 8
        and data[8:16] == b"WEBPVP8L"
        and data[20] == 0x2F
        and 20 + chunk + (chunk % 2) == len(data)
        and (chunk % 2 == 0 or data[-1] == 0)
        and dimensions == ((width - 1) | ((height - 1) << 14))
    )
