"""With photobleach correction and histogram matching both on, the correction has no effect on the frames: histogram
matching maps each frame onto the intensity distribution of the reference frame by the order of its pixel values,
which adding a constant does not change. The automatic rescale (the 1-99% percentiles of each frame) undoes it almost
as well, a fixed rescale range does not. Reading such a cfg says so (FileOps #87)."""
import logging
from unittest.mock import patch

import numpy as np
import pytest

from fileops.export.config_data_section import read_data_section
from fileops.image.imagemeta import MetadataImage

CFG = """
[DATA]
image = data.tif
channel = all
photobleach_correction = yes
histogram_matching = yes

[CHANNEL-1]
name = first
"""


class _Image:
    """Stub ImageFile: two frames of one channel, processed like ImageFile.z_projection()."""
    frames, channels, zstacks = [0, 1], [0], [0]
    series, series_id, channel_subset = 0, 0, None
    n_frames, n_channels, n_zstacks = 2, 1, 1

    def __init__(self, folder):
        self.image_path, self.base_path = folder / "data.tif", folder
        self.processing_deque = []

    def add_processor(self, processor):
        processor.on_added(self)
        self.processing_deque.append(processor)

    def z_projection(self, frame, channel, projection='max', skip_proc=False):
        mdi = MetadataImage(reader="stub", image=np.arange(16, dtype=np.uint16).reshape(4, 4) * (frame + 1),
                            pix_per_um=1.0, um_per_pix=1.0, time_interval=1.0, timestamp=0.0, frame=frame,
                            channel=channel, z=0, width=4, height=4, intensity_range=(0, 255))
        if not skip_proc:
            for proc in self.processing_deque:
                mdi = proc.process(mdi)
        return mdi


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="FileOps #87: nothing says that histogram matching undoes the photobleach correction")
def test_reading_a_cfg_with_both_warns_that_the_correction_has_no_effect(tmp_path, caplog):
    (tmp_path / "data.tif").write_bytes(b"stub")
    (tmp_path / "movie.cfg").write_text(CFG)
    with patch("fileops.export.config_data_section.load_image_file", return_value=_Image(tmp_path)), \
            caplog.at_level(logging.WARNING):
        read_data_section(tmp_path / "movie.cfg")

    said = [r.getMessage().lower() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("photobleach" in m and "histogram matching" in m for m in said), said


AUTOMATIC_RESCALE = """
[DATA]
image = data.tif
channel = all
photobleach_correction = yes
rescale = yes

[CHANNEL-1]
name = first
"""
FIXED_RESCALE = AUTOMATIC_RESCALE + "rescale_min = 10\nrescale_max = 200\n"


def _warnings_reading(cfg_text, tmp_path, caplog):
    (tmp_path / "data.tif").write_bytes(b"stub")
    (tmp_path / "movie.cfg").write_text(cfg_text)
    with patch("fileops.export.config_data_section.load_image_file", return_value=_Image(tmp_path)), \
            caplog.at_level(logging.WARNING):
        read_data_section(tmp_path / "movie.cfg")
    return [r.getMessage().lower() for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="FileOps #87: nothing says that the automatic rescale undoes the photobleach correction")
def test_an_automatic_rescale_warns_that_the_correction_has_almost_no_effect(tmp_path, caplog):
    said = _warnings_reading(AUTOMATIC_RESCALE, tmp_path, caplog)

    assert any("photobleach" in m and "rescal" in m for m in said), said


def test_a_fixed_rescale_range_keeps_the_correction_and_gives_no_warning(tmp_path, caplog):
    said = _warnings_reading(FIXED_RESCALE, tmp_path, caplog)

    assert not any("photobleach" in m for m in said), said
