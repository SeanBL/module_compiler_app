from PIL import Image, ImageSequence
from pathlib import Path


def convert_to_webp(
    input_path: Path,
    output_path: Path,
    quality=80
):
    try:
        with Image.open(input_path) as img:

            output_path = output_path.with_suffix(".webp")

            # Handle animated GIFs
            if getattr(img, "is_animated", False):
                MAX_FRAMES = 20

                frames = []
                durations = []

                for i, frame in enumerate(
                    ImageSequence.Iterator(img)
                ):
                    if i >= MAX_FRAMES:
                        print(
                            f"⚠️ Truncated GIF to "
                            f"{MAX_FRAMES} frames: "
                            f"{input_path.name}"
                        )
                        break

                    dur = frame.info.get("duration", 100)
                    dur = max(20, int(dur))
                    durations.append(dur)

                    frame = frame.convert("RGBA")

                    # Composite transparent frames onto white
                    background = Image.new(
                        "RGBA",
                        frame.size,
                        (255, 255, 255, 255)
                    )

                    frame = Image.alpha_composite(
                        background,
                        frame
                    ).convert("RGB")

                    frames.append(frame)

                if not frames:
                    raise RuntimeError(
                        f"No frames extracted from GIF: "
                        f"{input_path.name}"
                    )

                base_size = frames[0].size
                frames = [
                    frame.resize(base_size)
                    for frame in frames
                ]

                frames[0].save(
                    output_path,
                    format="WEBP",
                    save_all=True,
                    append_images=frames[1:],
                    duration=durations,
                    quality=quality,
                    method=6,
                    loop=2
                )

            else:
                # Properly handle transparent PNGs
                if img.mode in ("RGBA", "LA") or (
                    img.mode == "P"
                    and "transparency" in img.info
                ):
                    img = img.convert("RGBA")

                    background = Image.new(
                        "RGBA",
                        img.size,
                        (255, 255, 255, 255)
                    )

                    img = Image.alpha_composite(
                        background,
                        img
                    ).convert("RGB")

                else:
                    img = img.convert("RGB")

                img.save(
                    output_path,
                    "WEBP",
                    quality=quality,
                    method=6
                )

        return output_path.name

    except Exception as e:
        from ..diagnostics import CURRENT
        from ..build_workspace import record_failure
        report = CURRENT.get()
        if report:
            record_failure(report.build_dir, 'image conversion')
            report.add('ASSET_PROCESSING_FAILED', 'The referenced image could not be converted.',
                       category='file processing', provenance=report.context, original=input_path.name,
                       correction='Check that the image can be opened and review failure.log for details.')
        print(
            f"❌ Failed to convert "
            f"{input_path}: {e}"
        )
        return input_path.name