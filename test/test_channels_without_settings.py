"""Channels selected by [DATA] without a [CHANNEL-xx] section are skipped by rescaling and histogram matching
(TODO point 80), instead of failing with `KeyError: <channel>` while the cfg is read."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from fileops.export.config_data_section import read_data_section
from fileops.image.imagemeta import MetadataImage
from fileops.image.ops.histogram_match_proc import HistogramMatchProcessor
from fileops.image.ops.rescale_proc import RescaleProcessor

CFG = """
[DATA]
image = data.tif
channel = all
rescale = yes
histogram_matching = yes

[CHANNEL-1]
name = first
rescale_min = 10
rescale_max = 200

[CHANNEL-4]
name = last
rescale_min = 10
rescale_max = 200
"""


def _mdi(channel):
    return MetadataImage(reader="stub", image=np.arange(16, dtype=np.uint16).reshape(4, 4) * 10,
                         pix_per_um=1.0, um_per_pix=1.0, time_interval=1.0, timestamp=0.0, frame=0, channel=channel,
                         z=0, width=4, height=4, intensity_range=(0, 255))


class _FourChannelImage:
    """Stub ImageFile with four channels that processes frames like ImageFile.z_projection()."""
    frames = [0, 1]
    channels = [0, 1, 2, 3]
    zstacks = [0]
    series = 0
    n_frames = 2
    n_channels = 4
    image_path = Path("data.tif")
    n_zstacks = 1

    def __init__(self, *args, **kwargs):
        self.processing_deque = []
        self.projected = []

    def add_processor(self, processor):
        processor.on_added(self)
        self.processing_deque.append(processor)

    def z_projection(self, frame, channel, projection='max', skip_proc=False):
        self.projected.append(channel)
        mdi = _mdi(channel)
        if not skip_proc:
            for proc in self.processing_deque:
                mdi = proc.process(mdi)
        return mdi


class TestChannelsWithoutSettings(unittest.TestCase):
    def _read(self, text=CFG):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "data.tif").write_bytes(b"stub")
        (tmp / "movie.cfg").write_text(text)
        img = _FourChannelImage()
        with patch("fileops.export.config_data_section.load_image_file", return_value=img):
            read_data_section(tmp / "movie.cfg")
        return img

    def test_reading_does_not_fail_and_references_only_channels_with_settings(self):
        img = self._read()
        hm = next(p for p in img.processing_deque if isinstance(p, HistogramMatchProcessor))
        self.assertEqual(sorted(hm.reference_img), [0, 3])
        self.assertEqual(sorted(img.projected), [0, 3])  # no plane is read for channels 1 and 2

    def test_warns_once_naming_the_channels_without_section(self):
        with self.assertLogs("export", level="WARNING") as logs:
            self._read()
        messages = [m for m in logs.output if "no [CHANNEL-xx] section" in m]
        self.assertEqual(len(messages), 1)
        self.assertIn("[1, 2]", messages[0])

    def test_no_warning_when_every_selected_channel_has_a_section(self):
        text = CFG.replace("channel = all", "channel = [0,3]")
        with self.assertNoLogs("export", level="WARNING"):
            img = self._read(text)
        hm = next(p for p in img.processing_deque if isinstance(p, HistogramMatchProcessor))
        self.assertEqual(sorted(hm.reference_img), [0, 3])


class TestRescaleProcessorWithoutSettings(unittest.TestCase):
    def setUp(self):
        self.proc = RescaleProcessor({0: {"name": "first", "color": "#ffffff", "rescale_min": 10, "rescale_max": 200}})

    def test_channel_without_settings_passes_through_unchanged(self):
        mdi = _mdi(2)
        self.assertIs(self.proc.process(mdi), mdi)

    def test_warns_once_per_channel(self):
        with self.assertLogs("ImageProcessor", level="WARNING") as logs:
            for _ in range(3):
                self.proc.process(_mdi(2))
            self.proc.process(_mdi(1))
        self.assertEqual(len(logs.output), 2)

    def test_channel_with_settings_is_still_rescaled(self):
        mdi = _mdi(0)
        self.assertFalse(np.array_equal(self.proc.process(mdi).image, mdi.image))
