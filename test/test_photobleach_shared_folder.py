"""The photobleach statistics of an image file live next to it, in files that are named after the series and the
channel (``photobleach_s0ch00.safe_to_delete.xlsx``) and not after the image file. An nd2 file holds several series, so
the series number is in the name; but two image files in one folder have a series 0 each.

The tests follow the processor through its two passes (the first only records statistics while the frames are drawn,
the second fits a curve and corrects) with a stand-in for what it reads of an ImageFile, and try to break the claim that
two files of a folder share their statistics: the controls say where that cannot happen.
"""
import itertools
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import numpy as np
import pytest

from fileops.image.imagemeta import MetadataImage
from fileops.image.ops import PhotoBleachProcessor

N_FRAMES = 8

# the statistics of a file are looked up by series and channel in the folder of the file: another file of the folder
# finds them. Until FileOps #84 is fixed these tests are expected to fail; when it is, strict makes them fail as a
# reminder to take the marker away.
SHARED_BY_FOLDER = pytest.mark.xfail(strict=True, reason="FileOps #84: photobleach statistics are named per series and "
                                                        "channel, not per image file, so the files of a folder share "
                                                        "them")


class Stack:
    """What PhotoBleachProcessor reads of an ImageFile."""

    def __init__(self, path, n_frames=N_FRAMES, series=0):
        self.image_path = Path(path)
        self.base_path = self.image_path.parent
        self.series_id = series
        self.n_frames = n_frames
        self.frames = list(range(n_frames))
        self.channels = {0, 1}


def fast(frame, channel):
    """Mean intensity of a stack that bleaches fast."""
    return 300 + 700 * np.exp(-0.30 * frame) + 40 * channel


def slow(frame, channel):
    """Mean intensity of another stack, which bleaches slowly."""
    return 800 + 200 * np.exp(-0.05 * frame) + 40 * channel


def projection(frame, channel, level):
    image = np.full((4, 4), level, dtype=np.uint16)
    return MetadataImage(reader="test", image=image, pix_per_um=1.0, um_per_pix=1.0, frame=frame, timestamp=None,
                         time_interval=None, channel=channel, z=-101, width=4, height=4,
                         intensity_range=[int(level), int(level)])


def load(stack):
    """What the cfg does when it adds the processor to an image file."""
    processor = PhotoBleachProcessor()
    processor.on_added(stack)
    return processor


def status(processor):
    return processor.photobleach_dict["model"]["status"]


def render(stack, mean):
    """Load the processor and draw every frame; a processor that has no model records the statistics meanwhile."""
    processor = load(stack)
    for frame, channel in itertools.product(stack.frames, sorted(stack.channels)):
        processor.process(projection(frame, channel, mean(frame, channel)))
    return processor


def corrected(stack, mean):
    """Two renders: the first records, the second has the model."""
    assert status(render(stack, mean)) != "ready"
    processor = load(stack)
    assert status(processor) == "ready"
    return processor


class TestWhatIsShared:
    def test_the_second_render_of_a_file_has_its_own_model(self, tmp_path):
        a = Stack(tmp_path / "a.nd2")
        processor = corrected(a, fast)
        assert processor.photobleach_dict["model"]["channel"][0] is not None

    def test_two_series_of_a_folder_do_not_share_statistics(self, tmp_path):
        corrected(Stack(tmp_path / "a.nd2", series=0), fast)

        other_series = load(Stack(tmp_path / "a.nd2", series=1))

        assert status(other_series) != "ready"

    def test_two_folders_do_not_share_statistics(self, tmp_path):
        (tmp_path / "one").mkdir()
        (tmp_path / "two").mkdir()
        corrected(Stack(tmp_path / "one" / "a.nd2"), fast)

        other_folder = load(Stack(tmp_path / "two" / "b.nd2"))

        assert status(other_folder) != "ready"

    @SHARED_BY_FOLDER
    def test_a_second_file_in_the_folder_does_not_get_the_curve_of_the_first(self, tmp_path):
        a_model = corrected(Stack(tmp_path / "a.nd2"), fast).photobleach_dict["model"]["channel"][0]

        b = load(Stack(tmp_path / "b.nd2"))

        assert status(b) != "ready", "b was given the statistics that a recorded"
        assert b.photobleach_dict["model"]["channel"].get(0) != a_model

    @SHARED_BY_FOLDER
    def test_a_second_file_with_more_frames_leaves_the_first_one_its_statistics(self, tmp_path):
        corrected(Stack(tmp_path / "a.nd2"), fast)
        before = sorted(p.name for p in tmp_path.glob("photobleach_*.xlsx"))
        assert before, "the first file has to have left its statistics"

        load(Stack(tmp_path / "b.nd2", n_frames=N_FRAMES + 2))

        assert sorted(p.name for p in tmp_path.glob("photobleach_*.xlsx")) == before
        assert status(load(Stack(tmp_path / "a.nd2"))) == "ready"

    @SHARED_BY_FOLDER
    def test_each_of_two_files_ends_with_the_curve_of_its_own_data(self, tmp_path):
        a_model = corrected(Stack(tmp_path / "a.nd2"), fast).photobleach_dict["model"]["channel"][0]
        b_model = corrected(Stack(tmp_path / "b.nd2"), slow).photobleach_dict["model"]["channel"][0]

        assert not np.allclose(a_model, b_model)
