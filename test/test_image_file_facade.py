import pickle
import unittest
from collections import deque
from pathlib import Path

import numpy as np

from fileops.image import ImageFile, ImageFileFacade, projection_key
from fileops.image._base import ImageFileBase
from fileops.image.exceptions import NotServedError
from fileops.image.imagemeta import metadataimage_like
from fileops.image.ops import ZProjection, z_volume

# what the renderer, the composers and the overlays of MovieRender read of an ImageFile (FakeImage in its tests)
RENDER_PATH = ('frames', 'channels', 'zstacks', 'series', 'n_frames', 'n_channels', 'n_zstacks', 'um_per_z',
               'um_per_pix', 'pix_per_um', 'width', 'height', 'time_interval', 'timestamps', 'image_path',
               'base_path', 'processing_deque')


class _Times:
    """Stand-in for an ImageProcessor: it multiplies the image, and points to the ImageFile that it was added to."""

    def __init__(self, factor):
        self.factor = factor

    def on_added(self, imf):
        self.imf = imf

    def process(self, mdi):
        return metadataimage_like(mdi, mdi.image * self.factor)


class _Volume(ImageFile):
    """An ImageFile that has not been constructed: 3 frames x 6 z-planes x 2 channels in memory, and a reader that is
    heavy to pickle."""

    def __init__(self, processors=()):
        rng = np.random.default_rng(3)
        self.volume = rng.integers(0, 6000, size=(3, 6, 2, 5, 7), dtype=np.uint16)  # t, z, c, y, x
        self.image_path, self.base_path = Path("data/volume.tif"), Path("data")
        self.frames, self.channels, self.zstacks = [0, 1, 2], {0, 1}, list(range(6))
        self.n_frames, self.n_channels, self.n_zstacks = 3, 2, 6
        self.timestamps, self.time_interval = [0.0, 60.0, 120.0], 60.0
        self.pix_per_um, self.um_per_pix, self.um_per_z, self.width, self.height = 2.0, 0.5, 1.5, 7, 5
        self.z_subset = None
        self.all_planes = [f"c{c}z{z}t{t}" for t in range(3) for z in range(6) for c in range(2)]
        self.all_planes_md_dict = {plane: ix for ix, plane in enumerate(self.all_planes)}
        self.processing_deque = deque()
        for processor in processors:
            self.add_processor(processor)
        self._reader = bytes(20_000_000)  # what a reader holds: it is not metadata, and it is heavy to pickle
        self._zcache_state = self._zcache_priority = self._zcache_lock = None  # no shared cache: read directly

    def _image(self, plane, **kwargs):
        c, z, t = (int(v) for v in plane.replace("c", " ").replace("z", " ").replace("t", " ").split())
        return type("Plane", (), {"image": self.volume[t, z, c].copy()})()


class TestImageFileFacade(unittest.TestCase):
    """What a render worker gets of an ImageFile: its metadata and processors, and the images that the reader in the
    parent read for it (FileOps #83)."""

    def setUp(self):
        self.parent = _Volume([_Times(2)])
        self.facade = ImageFileFacade(self.parent)

    def read(self, frame, channels=(0, 1), projection='max', z_subset=None):
        """What the reader in the parent sends with a job: the raw projections of a frame."""
        return {projection_key(self.parent, frame, c, projection, z_subset):
                    self.parent.z_projection(frame, c, projection=projection, z_subset=z_subset, skip_proc=True)
                for c in channels}

    def test_keeps_the_metadata_of_the_image_file(self):
        self.assertIsInstance(self.facade, ImageFile)
        for name in (*ImageFileBase.__annotations__, *RENDER_PATH):
            with self.subTest(name=name):
                if name != 'processing_deque' and hasattr(self.parent, name):
                    self.assertEqual(getattr(self.facade, name), getattr(self.parent, name))

    def test_keeps_nothing_that_reads_the_file(self):
        self.assertFalse(hasattr(self.facade, '_reader'))
        self.assertFalse(hasattr(self.facade, 'volume'))

    def test_pickles_light_whatever_the_reader_holds(self):
        self.assertGreater(len(pickle.dumps(self.parent)), 20_000_000)

        self.assertLess(len(pickle.dumps(self.facade)), 50_000)

    def test_its_processors_point_to_it_and_not_to_the_image_file(self):
        self.assertIs(self.facade.processing_deque[0].imf, self.facade)
        self.assertIs(self.parent.processing_deque[0].imf, self.parent)  # the original is left as it was

    def test_serves_what_it_was_given_and_applies_the_processors(self):
        self.facade.serve(self.read(1))

        for c in (0, 1):
            np.testing.assert_array_equal(self.facade.z_projection(1, c).image, self.parent.z_projection(1, c).image)

    def test_serves_the_raw_image_when_asked_to_skip_the_processors(self):
        self.facade.serve(self.read(1))

        np.testing.assert_array_equal(self.facade.z_projection(1, 0, skip_proc=True).image,
                                      np.max(self.parent.volume[1, :, 0], axis=0))

    def test_finds_the_same_request_in_other_words(self):
        self.facade.serve(self.read(1, channels=[0]))

        for request in (dict(projection='all-max'), dict(projection=ZProjection.MAX), dict(z_subset=range(6)),
                        dict(z_subset={5, 4, 3, 2, 1, 0}), dict(z_subset='all')):
            with self.subTest(request=request):
                self.assertEqual(self.facade.z_projection(1, 0, **request).frame, 1)

    def test_raises_for_a_request_that_was_not_served(self):
        self.facade.serve(self.read(1, channels=[0]))

        for frame, channel, request in ((2, 0, {}), (1, 1, {}), (1, 0, dict(projection='min')),
                                        (1, 0, dict(z_subset=[0, 1]))):
            with self.subTest(frame=frame, channel=channel, request=request):
                with self.assertRaises(NotServedError) as ctx:
                    self.facade.z_projection(frame, channel, **request)
                self.assertIn(f"frame {frame}, channel {channel}", str(ctx.exception))

    def test_raises_for_8_bit_even_when_the_image_was_served(self):
        self.facade.serve(self.read(1, channels=[0]))

        with self.assertRaises(NotServedError):
            self.facade.z_projection(1, 0, as_8bit=True)

    def test_raises_for_every_read_of_the_file(self):
        for read in (lambda: self.facade.image(0), lambda: self.facade.image_series(),
                     lambda: z_volume(self.facade, 0, 0)):
            with self.assertRaises(NotServedError):
                read()

    def test_serving_replaces_what_it_held(self):
        self.facade.serve(self.read(1))
        self.facade.serve(self.read(2))

        self.assertEqual(self.facade.z_projection(2, 0).frame, 2)
        with self.assertRaises(NotServedError):
            self.facade.z_projection(1, 0)

    def test_serves_after_it_was_pickled(self):
        worker_facade = pickle.loads(pickle.dumps(self.facade))

        worker_facade.serve(self.read(1))

        np.testing.assert_array_equal(worker_facade.z_projection(1, 1).image, self.parent.z_projection(1, 1).image)


if __name__ == '__main__':
    unittest.main()
