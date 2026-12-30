# HealthMAP Module Compiler 1.2.2

- Apply EXIF rotation and mirroring before image conversion while preserving source bytes.
- Validate published raster and passive SVG images, including images in resources;
  reject invalid, unsafe or unsupported assets with structured diagnostics.
- Preserve supported animation frames, timing, looping and transparency, and block
  publication when conversion cannot preserve them within the documented safety limits.
- Retain WebP quality 80/method 6 and native image dimensions without automatic resizing.

Image-processing automated validation, manual acceptance and final diff review passed
with the documented pre-existing version-baseline test failure and Node-unavailable
diagnostic-control test skip retained. Executable packaging and release publication
are separate steps; no 1.2.2 executable validation is claimed here.

## HealthMAP Module Compiler 1.2.1

- Fix revised source export on Windows when staging paths exceed 260 characters,
  without registry changes or shortened asset filenames. Existing verification,
  package layout and atomic publication safeguards remain intact.
- Distinguish filesystem read/write failures from source or snapshot verification errors.
- Show export processing feedback and prevent duplicate submissions during generation.

Validated against the retained PFA training package and its two confirmed image selections.
Manual acceptance passed: the operator downloaded the revised PFA source package using RC1.

## HealthMAP Module Compiler 1.2.0

- Compile safely in isolated working builds with validation before module publication.
- Find problems through structured diagnostics, annotated Word downloads and guided
  navigation through outstanding blockers.
- Reuse uploaded and shared-library assets with conservative verified recovery.
- Inspect advisory visual matches, browse/search the image library and explicitly
  confirm corrections before recompiling. Unsupported or uncertain cases still need
  Word editing.
- Export revised source packages with selected images for further authoring, including
  when document errors block compilation. These are not distributable runtime modules.
- Review temporary working storage and explicitly confirm cleanup. Seven days is the
  default eligibility threshold; nothing is deleted automatically. Keep original source
  packages and completed modules externally: the compiler is not a module repository.
- Windows diagnostic logging now tolerates console encodings that cannot represent
  authored Unicode or diagnostic symbols.

The existing module format, identifiers, media codecs and HealthMAP integration contracts
are preserved. Representative runtime packages matched the accepted baseline, with only
the compiler version metadata changing to 1.2.0 in final comparisons.

Deployment limitations: FFmpeg must be on PATH for video processing and is not bundled.
Clean-machine Windows verification remains outstanding. Android device testing is
explicitly deferred until routine module deployment; no Android execution is claimed.
The previously accepted automated browser GPU failure and shell Node skip remain.
Conservative correction eligibility and uncertain-workspace protection are intentional.
