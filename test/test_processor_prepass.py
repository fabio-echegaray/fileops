"""A pre-pass hands every frame of a movie to the processors that need them all before the first one, through the
ImageFile (FileOps #88); MovieRender #105 (f) runs it before a render. With photobleach the first render is then
corrected, with the curve that a second render would fit on the statistics that the first one recorded."""
from collections import deque

import matplotlib

matplotlib.use("Agg")
import numpy as np

from fileops.image import ImageFile
from fileops.image.imagemeta import MetadataImage, metadataimage_like
from fileops.image.ops import HistogramMatchProcessor, PhotoBleachProcessor
from fileops.image.ops.image_processor import ImageProcessor

N_FRAMES = 8


def frame_image(frame, channel):
    """A projection of a stack that bleaches."""
    level = 300 + 700 * np.exp(-0.30 * frame) + 40 * channel
    image = (level + np.arange(16).reshape(4, 4) * 10).astype(np.uint16)
    return MetadataImage(reader="test", image=image, pix_per_um=1.0, um_per_pix=1.0, frame=frame, timestamp=None,
                         time_interval=None, channel=channel, z=-101, width=4, height=4,
                         intensity_range=[int(image.min()), int(image.max())])


class Stack(ImageFile):
    """An ImageFile that is not constructed: what the processors and a pre-pass read of one, and a log of its reads."""

    def __init__(self, folder, n_frames=N_FRAMES):
        self.image_path, self.base_path, self._series = folder / "data.nd2", folder, 0
        self.n_frames, self.frames, self.channels, self.channel_subset = n_frames, list(range(n_frames)), {0, 1}, None
        self.processing_deque = deque()
        self.reads = []

    def z_projection(self, frame, channel, *args, projection='max', z_subset=None, skip_proc=False, as_8bit=False):
        self.reads.append((frame, channel, skip_proc))
        mdi = frame_image(frame, channel)
        if not skip_proc:
            for processor in self.processing_deque:
                mdi = processor.process(mdi)
        return mdi


def run_prepass(stack):
    """What MovieRender's pre-pass does: every frame read without processing, handed over, then done."""
    for frame in stack.frames:
        for channel in sorted(stack.channels):
            stack.prepass(stack.z_projection(frame, channel, skip_proc=True))
    stack.prepass_done()


def rendered(stack):
    return [stack.z_projection(frame, channel).image for frame in stack.frames for channel in sorted(stack.channels)]


def with_photobleach(folder, *others):
    stack = Stack(folder)
    stack.add_processor(PhotoBleachProcessor())
    for processor in others:
        stack.add_processor(processor)
    return stack


def status(stack):
    return stack.processing_deque[0].photobleach_dict["model"]["status"]


class Passing(ImageProcessor):
    def __init__(self, factor=1, prepass=False):
        self.factor, self._needs, self.got, self.done = factor, prepass, [], 0

    def on_added(self, imf):
        self.imf = imf

    def process(self, mdi, *args, **kwargs):
        return metadataimage_like(mdi, mdi.image * self.factor)

    def needs_prepass(self):
        return self._needs

    def prepass(self, mdi):
        self.got.append(mdi)

    def prepass_done(self):
        self.done += 1


def test_a_processor_needs_no_prepass_unless_it_says_so(tmp_path):
    stack = Stack(tmp_path)
    stack.add_processor(Passing())

    assert not stack.needs_prepass()
    stack.prepass(frame_image(0, 0))  # nothing to hand it to
    stack.prepass_done()


def test_a_frame_goes_to_the_first_processor_that_needs_it_through_the_ones_before_it(tmp_path):
    stack = Stack(tmp_path)
    before, first, second = Passing(factor=2), Passing(prepass=True), Passing(prepass=True)
    for processor in (before, first, second):
        stack.add_processor(processor)

    stack.prepass(frame_image(3, 1))
    stack.prepass_done()

    (mdi,), = [first.got]
    np.testing.assert_array_equal(mdi.image, frame_image(3, 1).image * 2)
    assert second.got == [] and before.got == []
    assert (before.done, first.done, second.done) == (1, 1, 1)


def test_photobleach_needs_a_prepass_until_it_has_its_curve(tmp_path):
    stack = with_photobleach(tmp_path)
    assert stack.needs_prepass() and status(stack) == "not enough data"

    run_prepass(stack)

    assert not stack.needs_prepass() and status(stack) == "ready"
    assert not with_photobleach(tmp_path).needs_prepass()  # the next render loads the curve that the pre-pass fit


def test_after_a_prepass_the_first_render_is_corrected_with_the_curve_of_a_second_render(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    one_pass = with_photobleach(tmp_path / "a")
    run_prepass(one_pass)
    first_render = rendered(one_pass)

    rendered(with_photobleach(tmp_path / "b"))  # without a pre-pass, a first render only records the statistics
    second = with_photobleach(tmp_path / "b")
    second_render = rendered(second)

    assert status(second) == "ready"
    np.testing.assert_allclose(one_pass.processing_deque[0].photobleach_dict["model"]["channel"][0],
                               second.processing_deque[0].photobleach_dict["model"]["channel"][0])
    for a, b in zip(first_render, second_render):
        np.testing.assert_array_equal(a, b)
    assert any((a != raw.image).any() for a, raw in zip(first_render, (frame_image(f, c) for f in range(N_FRAMES)
                                                                       for c in (0, 1))))


def test_the_prepass_writes_no_statistics_file_of_the_frames_it_hands_over(tmp_path):
    stack = with_photobleach(tmp_path)
    for frame in stack.frames:
        for channel in (0, 1):
            stack.prepass(stack.z_projection(frame, channel, skip_proc=True))
    assert list(tmp_path.iterdir()) == []

    stack.prepass_done()

    assert sorted(p.name for p in tmp_path.glob("*.xlsx")) == ["photobleach_s0ch00.safe_to_delete.xlsx",
                                                              "photobleach_s0ch01.safe_to_delete.xlsx"]
    assert list(tmp_path.glob("*.temp")) == []


def test_a_prepass_that_could_read_no_frame_leaves_photobleach_as_it_was(tmp_path):
    stack = with_photobleach(tmp_path)

    stack.prepass_done()

    assert stack.needs_prepass() and status(stack) == "not enough data"


def test_histogram_matching_builds_its_reference_again_through_the_corrected_photobleach(tmp_path):
    stack = with_photobleach(tmp_path, HistogramMatchProcessor(3))
    matching = stack.processing_deque[-1]
    stack.reads.clear()

    run_prepass(stack)

    assert (3, 0, False) in stack.reads and (3, 1, False) in stack.reads  # read again, processed, when done
    fresh = with_photobleach(tmp_path, HistogramMatchProcessor(3))  # its photobleach is ready when it is added
    assert status(fresh) == "ready"
    for channel in (0, 1):
        np.testing.assert_array_equal(matching.reference_img[channel].image,
                                      fresh.processing_deque[-1].reference_img[channel].image)
