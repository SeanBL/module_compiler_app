"""Input safety budgets, not publication resize targets.

20 MP admits the existing 17.4 MP chalkboard and 4096-square masters. One
20 MP RGBA buffer is ~76 MiB; decoding/encoding can need several buffers.
Matching stays smaller because its cache and pairwise work have a separate
budget. None of these limits authorizes resizing an over-budget source.
"""

MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_SOURCE_EDGE = 8192
MAX_SOURCE_PIXELS = 20_000_000
MAX_MATCH_PIXELS = 8_000_000
MAX_ANIMATION_FRAMES = 100
MAX_ANIMATION_PIXELS = 32_000_000
MAX_ANIMATION_DURATION_MS = 30_000
# WebP leaves 0 and often <=10 ms playback implementation-defined. Never clamp.
MIN_FRAME_DURATION_MS = 11
MAX_SVG_NODES = 10_000
MAX_SVG_REFERENCE_DEPTH = 32
MAX_SVG_EXPANDED_NODES = 100_000


class ImageProcessingError(ValueError):
    """Controlled user-facing rejection; decoder details stay private."""

    def __init__(self, code, message, correction):
        super().__init__(message)
        self.code = code
        self.correction = correction


def check_file_size(size):
    if size > MAX_SOURCE_BYTES:
        raise ImageProcessingError(
            'IMAGE_INPUT_LIMIT', 'The image exceeds the 32 MiB source file limit.',
            'Supply a smaller source copy and keep the original master separately. '
            'The compiler does not resize inputs that exceed safety limits.')


def check_dimensions(size):
    width, height = size
    if (min(size) <= 0 or max(size) > MAX_SOURCE_EDGE
            or width * height > MAX_SOURCE_PIXELS):
        raise ImageProcessingError(
            'IMAGE_INPUT_LIMIT', 'The image exceeds the source limit of '
            '20 million pixels or 8192 pixels on either edge.',
            'Supply a source copy within both limits and retain the original master. '
            'These are decoding safety limits, not a publication resolution target.')
