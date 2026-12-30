"""Bounded validation shared by publication conversion and unchanged copies."""
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import os
import math
import warnings

from PIL import Image, ImageOps

from . import image_policy as policy
from .image_policy import ImageProcessingError, check_dimensions, check_file_size

RASTER_FORMATS = {'.png': 'PNG', '.jpg': 'JPEG', '.jpeg': 'JPEG',
                  '.gif': 'GIF', '.webp': 'WEBP'}
# Resources keep their bytes/names, but must not bypass image validation. Other
# resource types (PDFs etc.) retain their existing packaging behavior.
RESOURCE_IMAGE_EXTENSIONS = set(RASTER_FORMATS) | {
    '.svg', '.apng', '.bmp', '.tif', '.tiff', '.ico', '.avif', '.heic', '.heif'}


def invalid_image():
    return ImageProcessingError(
        'ASSET_PROCESSING_FAILED', 'The image is corrupted, truncated, or does not '
        'match its filename format.',
        'Open and re-export the original image in its correct supported format, '
        'then replace this source asset and recompile.')


@contextmanager
def open_raster(path):
    """Check bytes/header budgets before decoding; never change global Pillow flags."""
    path = Path(path)
    expected = RASTER_FORMATS.get(path.suffix.lower())
    if expected is None:
        raise ImageProcessingError(
            'ASSET_PROCESSING_FAILED', 'This image format is not supported for publication.',
            'Use an original PNG, JPEG, GIF, WebP or supported self-contained SVG image.')
    try:
        with path.open('rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            check_file_size(size)
            if expected == 'WEBP':
                header = stream.read(12)
                if (len(header) != 12 or header[:4] != b'RIFF' or header[8:] != b'WEBP'
                        or int.from_bytes(header[4:8], 'little') + 8 != size):
                    raise invalid_image()
            elif expected == 'GIF':
                if size == 0:
                    raise invalid_image()
                stream.seek(-1, os.SEEK_END)
                if stream.read(1) != b';':
                    raise invalid_image()
            stream.seek(0)
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                with Image.open(stream, formats=[expected]) as image:
                    if image.format != expected:
                        raise invalid_image()
                    check_dimensions(image.size)
                    yield image
    except ImageProcessingError:
        raise
    except (Image.DecompressionBombWarning, Image.DecompressionBombError) as error:
        raise ImageProcessingError(
            'IMAGE_INPUT_LIMIT', 'The image exceeds the decoder safety limits.',
            'Supply a smaller source image and keep the original master separately.') from error
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError) as error:
        raise invalid_image() from error


@dataclass(frozen=True)
class RasterInfo:
    format: str
    size: tuple
    frames: int = 1
    durations: tuple = ()
    loop: int | None = None


def unsupported_animation(reason):
    return ImageProcessingError(
        'IMAGE_ANIMATION_UNSUPPORTED', 'The animation cannot be preserved: ' + reason + '.',
        'Re-export the complete animation with supported whole-millisecond timing '
        'above 10 ms and supported looping, or supply a valid animated WebP. '
        'The compiler will not drop frames or substitute a still image.')


def animation_loop(image):
    loop = image.info.get('loop')
    # GIF counts repeats after initial playback; APNG/WebP count total cycles.
    # See Chromium webp_image_decoder.cc, RepetitionCount().
    if image.format == 'GIF':
        loop = 1 if loop is None else (0 if loop == 0 else loop + 1)
    elif loop is None:
        raise unsupported_animation('looping metadata is missing')
    if not isinstance(loop, int) or not 0 <= loop <= 65535:
        raise unsupported_animation('looping cannot be represented by WebP')
    return loop


def animation_frames(image):
    """Yield composed frames with budgets checked before load/copy.

    Pillow applies GIF/APNG disposal and blending while seeking. Callers must
    copy each yielded frame before advancing; validation retains no frame list.
    """
    if image.info.get('default_image'):
        raise unsupported_animation('APNG has a separate non-animation poster image')
    canvas, pixels, elapsed = image.size, 0, 0
    for index in range(policy.MAX_ANIMATION_FRAMES + 1):
        try:
            image.seek(index)
        except EOFError:
            return
        if index == policy.MAX_ANIMATION_FRAMES:
            raise ImageProcessingError(
                'IMAGE_ANIMATION_LIMIT', 'The animation exceeds 100 frames.',
                'Supply a complete animation within the supported frame and pixel budgets. '
                'No frames will be truncated automatically.')
        check_dimensions(image.size)
        if image.size != canvas:
            raise unsupported_animation('frame canvas dimensions change')
        pixels += image.width * image.height
        if pixels > policy.MAX_ANIMATION_PIXELS:
            raise ImageProcessingError(
                'IMAGE_ANIMATION_LIMIT', 'The animation exceeds 32 million cumulative frame pixels.',
                'Supply a smaller complete animation. The budget sums all composed frame '
                'canvases; the compiler does not remove frames or resize it automatically.')
        image.load()  # WebP durations become available after load().
        duration = image.info.get('duration')
        if (not isinstance(duration, (int, float)) or not math.isfinite(duration)
                or duration < policy.MIN_FRAME_DURATION_MS or duration != round(duration)):
            raise unsupported_animation('a frame duration is missing, fractional in '
                                        'milliseconds, or 10 ms or shorter')
        elapsed += int(duration)
        if elapsed > policy.MAX_ANIMATION_DURATION_MS:
            raise ImageProcessingError(
                'IMAGE_ANIMATION_LIMIT', 'The animation exceeds 30 seconds in one cycle.',
                'Supply a complete animation within 30 seconds per cycle; looping may '
                'remain infinite. The compiler does not shorten the animation.')
        yield image, int(duration)


def validate_raster(path):
    # verify() checks e.g. PNG CRCs; load() in a fresh decoder checks actual
    # compressed pixels, including formats whose verify() is a no-op.
    with open_raster(path) as image:
        image.verify()
    with open_raster(path) as image:
        if getattr(image, 'is_animated', False):
            loop = animation_loop(image)
            durations = tuple(duration for _, duration in animation_frames(image))
            return RasterInfo(image.format, image.size, len(durations), durations, loop)
        image.load()
        return RasterInfo(image.format, image.size)


def report_image_failure(path, error):
    """Collect build diagnostics; standalone callers receive the error."""
    from .diagnostics import CURRENT
    from .build_workspace import record_failure
    report = CURRENT.get()
    if report is None:
        raise error
    record_failure(report.build_dir, 'image validation / processing')
    report.add(error.code, str(error), category='file processing',
               provenance=report.context, original=Path(path).name,
               correction=error.correction)


def decode_static_preview(blob):
    """Selection/export previews share source budgets, not matching's 8 MP cap.

    Keep existing conservative mode/profile/animation exclusions. A preview is
    evidence, never a publication derivative or an original source replacement.
    """
    check_file_size(len(blob))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(BytesIO(blob), formats=list(set(RASTER_FORMATS.values()))) as image:
                check_dimensions(image.size)
                if (getattr(image, 'is_animated', False) or image.info.get('icc_profile')
                        or image.mode not in {'1', 'L', 'LA', 'P', 'RGB', 'RGBA'}):
                    raise ImageProcessingError(
                        'IMAGE_PREVIEW_UNSUPPORTED', 'This image is not supported for '
                        'static preview/selection (animation, color profile or precision).',
                        'Use its filename in Word to compile it through the normal image '
                        'validation policy, or supply a supported static RGB preview source. '
                        'Visual matching remains separately limited to 8 million pixels.')
                image.load()
                if image.getexif().get(274, 1) in range(2, 9):
                    with ImageOps.exif_transpose(image) as oriented:
                        return oriented.convert('RGBA')
                return image.convert('RGBA')
    except ImageProcessingError:
        raise
    except (Image.DecompressionBombWarning, Image.DecompressionBombError) as error:
        raise ImageProcessingError('IMAGE_INPUT_LIMIT', 'The image exceeds decoder safety limits.',
                                   'Supply a smaller source copy and retain the original master.') from error
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError) as error:
        raise invalid_image() from error
