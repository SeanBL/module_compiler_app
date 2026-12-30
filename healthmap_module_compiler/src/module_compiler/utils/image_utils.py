"""Publication-only processing. Source/snapshot bytes are never rewritten."""
from pathlib import Path
import shutil

from PIL import Image, ImageOps, ImageChops

from ..image_policy import ImageProcessingError
from ..image_validation import (open_raster, report_image_failure,
                                validate_raster, animation_frames, unsupported_animation)


def _processing_failure():
    return ImageProcessingError(
        'ASSET_PROCESSING_FAILED', 'The image could not be processed for publication.',
        'Check that the source opens correctly and that disk space and file permissions '
        'are available. Review failure.log if the problem persists.')


def _save_webp(image, path, quality, **options):
    try:
        image.save(path, 'WEBP', quality=quality, method=6, **options)
    except Exception as error:
        raise _processing_failure() from error


def _static_rgb(image):
    """Keep the established static white-background and unmanaged RGB behavior."""
    if image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info):
        with image.convert('RGBA') as rgba, Image.new('RGBA', image.size, 'white') as white:
            with Image.alpha_composite(white, rgba) as composed:
                return composed.convert('RGB')
    return image.convert('RGB')


def _convert_animation(input_path, output_path, info, quality):
    frames = []
    try:
        with open_raster(input_path) as image:
            if (image.info.get('icc_profile')
                    or image.mode not in {'1', 'L', 'LA', 'P', 'RGB', 'RGBA'}):
                raise unsupported_animation('profiled or high-precision animation conversion requires color management')
            for frame, _ in animation_frames(image):
                if image.getexif().get(274, 1) in range(2, 9):
                    with ImageOps.exif_transpose(frame) as oriented:
                        frames.append(oriented.convert('RGBA'))
                else:
                    frames.append(frame.convert('RGBA'))
        _save_webp(frames[0], output_path, quality, save_all=True, append_images=frames[1:],
                   duration=list(info.durations), loop=info.loop, background=(0, 0, 0, 0))
        actual = validate_raster(output_path)
        if (actual.frames != info.frames or actual.durations != info.durations
                or actual.loop != info.loop or actual.size != frames[0].size):
            raise unsupported_animation('the encoder changed frame count, timing, looping or canvas size')
        with open_raster(output_path) as output:
            for index, (decoded, _) in enumerate(animation_frames(output)):
                with decoded.convert('RGBA') as rgba:
                    with rgba.getchannel('A') as alpha, frames[index].getchannel('A') as expected:
                        if ImageChops.difference(alpha, expected).getbbox() is not None:
                            raise unsupported_animation('the encoder changed frame transparency/composition')
    finally:
        for frame in frames:
            frame.close()


def convert_to_webp(input_path: Path, output_path: Path, quality=80):
    output_path = Path(output_path).with_suffix('.webp')
    try:
        info = validate_raster(input_path)
        if info.frames > 1:
            _convert_animation(input_path, output_path, info, quality)
            return output_path.name
        with open_raster(input_path) as image:
            if image.getexif().get(274, 1) in range(2, 9):
                with ImageOps.exif_transpose(image) as oriented:
                    with _static_rgb(oriented) as rgb:
                        _save_webp(rgb, output_path, quality)
            else:
                with _static_rgb(image) as rgb:
                    _save_webp(rgb, output_path, quality)
        return output_path.name
    except ImageProcessingError as error:
        report_image_failure(input_path, error)
    except Exception as error:
        failure = _processing_failure()
        failure.__cause__ = error
        report_image_failure(input_path, failure)
    return None


def copy_validated_image(input_path, output_path):
    try:
        if Path(input_path).suffix.lower() == '.svg':
            from ..svg_validation import validate_svg
            validate_svg(input_path)
        else:
            validate_raster(input_path)
        shutil.copyfile(input_path, output_path)
        return Path(output_path).name
    except ImageProcessingError as error:
        report_image_failure(input_path, error)
    except Exception as error:
        failure = _processing_failure()
        failure.__cause__ = error
        report_image_failure(input_path, failure)
    return None
