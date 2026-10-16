import unittest
import unittest.mock
import weakref
from collections import deque
from types import SimpleNamespace

import numpy as np

from fileops.image import ImageFile
from fileops.image.exceptions import FrameNotFoundError
from fileops.image.ops import ZProjection, zprojection_from_str, depth_field, z_volume, z_projection


class TestZProjectionFromStr(unittest.TestCase):

    def test_depth_is_not_a_projection_type(self):
        # depth-coding is a rendering (colormap) concern, not a reducer over
        # z-planes, so it has no enum member and stays UNSPECIFIED here
        self.assertEqual(zprojection_from_str('depth'), ZProjection.UNSPECIFIED)
        self.assertEqual(zprojection_from_str('all-depth'), ZProjection.UNSPECIFIED)
        self.assertEqual(zprojection_from_str('code'), ZProjection.UNSPECIFIED)

    def test_unknown_string(self):
        self.assertEqual(zprojection_from_str('weird'), ZProjection.UNSPECIFIED)

    def test_non_string(self):
        self.assertIsNone(zprojection_from_str(ZProjection.MAX))

    def test_normal_projection(self):
        self.assertEqual(zprojection_from_str('all-max'), ZProjection.MAX)
        self.assertEqual(zprojection_from_str('mean'), ZProjection.MEAN)
        self.assertEqual(zprojection_from_str('median'), ZProjection.MEDIAN)


class _PlaneFileStub:
    """Stub exposing the plane-reading API that _read_planes relies on."""

    def __init__(self, n=4, height=4, width=5):
        self.n_zstacks = n
        self.planes = [np.full((height, width), i, dtype=np.uint16) for i in range(n)]
        self.log = unittest.mock.MagicMock()

    def ix_at(self, channel, z, frame):
        return z

    def plane_at(self, channel, z, frame):
        return z

    def _image(self, ix):
        return SimpleNamespace(image=self.planes[ix])


class TestZVolume(unittest.TestCase):

    def test_returns_volume_of_all_planes(self):
        out = z_volume(_PlaneFileStub(), frame=0, channel=0)
        self.assertEqual(out.shape, (4, 4, 5))
        np.testing.assert_array_equal(out[2], 2)

    def test_z_subset(self):
        out = z_volume(_PlaneFileStub(), frame=0, channel=0, z_subset=[1, 3])
        self.assertEqual(out.shape, (2, 4, 5))
        np.testing.assert_array_equal(out[0], 1)
        np.testing.assert_array_equal(out[1], 3)

    def test_dtype_preserved(self):
        out = z_volume(_PlaneFileStub(), frame=0, channel=0)
        self.assertEqual(out.dtype, np.uint16)

    def test_empty_subset_raises(self):
        with self.assertRaises(FrameNotFoundError):
            z_volume(_PlaneFileStub(), frame=0, channel=0, z_subset=[])

    def test_output_feeds_depth_field(self):
        vol = z_volume(_PlaneFileStub(), frame=0, channel=0)
        # all pixels are brightest at the top plane (index n-1)
        field = depth_field(vol)
        np.testing.assert_array_equal(field, np.ones((4, 5)))


class TestDepthField(unittest.TestCase):

    def setUp(self):
        # 4 slices progressively shifted toward the bottom-right corner
        vol = np.zeros((4, 8, 8), dtype=np.float64)
        for k in range(4):
            vol[k, k, k] = 1.0 + k
        self.vol = vol

    def test_returns_2d_field(self):
        out = depth_field(self.vol)
        self.assertEqual(out.shape, (8, 8))
        self.assertEqual(out.ndim, 2)

    def test_dtype_is_float(self):
        out = depth_field(self.vol)
        self.assertTrue(np.issubdtype(out.dtype, np.floating))

    def test_values_in_unit_range(self):
        out = depth_field(self.vol)
        self.assertGreaterEqual(out.min(), 0.0)
        self.assertLessEqual(out.max(), 1.0)

    def test_encodes_argmax_z(self):
        out = depth_field(self.vol)
        # pixel (0, 0) peaks at z=0 (bottom), pixel (3, 3) peaks at z=3 (top)
        self.assertEqual(out[0, 0], 0.0)
        self.assertEqual(out[3, 3], 1.0)

    def test_flat_volume_points_bottom(self):
        flat = np.ones((4, 5, 5))
        out = depth_field(flat)
        np.testing.assert_array_equal(out, np.zeros((5, 5)))

    def test_single_slice(self):
        vol = np.random.rand(1, 6, 6)
        out = depth_field(vol)
        np.testing.assert_array_equal(out, np.zeros((6, 6)))


class _MulProcessor:
    """Minimal stand-in for an ImageProcessor (photobleach/rescale/histogram
    matching all implement .process(mdi) -> mdi)."""

    def __init__(self, factor):
        self._factor = factor

    def process(self, mdi):
        mdi.image = mdi.image * self._factor
        return mdi


class _ImageFile2DStub(ImageFile):
    """ImageFile never constructed: only z_projection() on a 2D (n_zstacks==1)
    file is exercised, so the powered-up parts used by that method suffice."""

    def __init__(self, planes, processors):
        self.n_zstacks = 1
        self.planes = planes
        self.processing_deque = deque(processors)

    def ix_at(self, channel, z, frame):
        return frame

    def image(self, ix, as_8bit=False):
        if 0 <= ix < len(self.planes):
            return SimpleNamespace(image=self.planes[ix].copy())
        return None

    def z_projection(self, *args, **kwargs):
        return ImageFile.z_projection(self, *args, **kwargs)


class TestImageFileZProjection2DProcessors(unittest.TestCase):
    """Regression: ImageFile.z_projection() on n_zstacks==1 files (2D time
    series) must still run the processing deque. The earlier shortcut returned
    the raw plane, silently dropping photobleach/rescale/histogram-matching."""

    def test_2d_shortcut_applies_processors(self):
        imf = _ImageFile2DStub(
            planes=[np.full((4, 4), 3, dtype=np.uint16)],
            processors=[_MulProcessor(10)],
        )
        out = imf.z_projection(frame=0, channel=0, projection='max')
        np.testing.assert_array_equal(out.image, np.full((4, 4), 30, dtype=np.uint16))

    def test_2d_shortcut_skip_proc_returns_raw(self):
        imf = _ImageFile2DStub(
            planes=[np.full((4, 4), 3, dtype=np.uint16)],
            processors=[_MulProcessor(10)],
        )
        out = imf.z_projection(frame=0, channel=0, projection='max', skip_proc=True)
        np.testing.assert_array_equal(out.image, np.full((4, 4), 3, dtype=np.uint16))

    def test_2d_shortcut_missing_plane_returns_none(self):
        imf = _ImageFile2DStub(
            planes=[np.full((4, 4), 3, dtype=np.uint16)],
            processors=[_MulProcessor(10)],
        )
        self.assertIsNone(imf.z_projection(frame=9, channel=0, projection='max'))


if __name__ == '__main__':
    unittest.main()


class _VolumeFileStub(_PlaneFileStub):
    """Planes read from a given volume; keeps track of how many of the arrays it handed out are still alive."""

    pix_per_um = um_per_pix = 1.0

    def __init__(self, volume):
        self.volume = volume
        self.n_zstacks = len(volume)
        self.height, self.width = volume.shape[1:3]
        self.log = unittest.mock.MagicMock()
        self._handed_out = list()
        self.most_alive = 0

    def _image(self, ix):
        self.most_alive = max(self.most_alive, sum(ref() is not None for ref in self._handed_out) + 1)
        plane = self.volume[ix].copy()
        self._handed_out.append(weakref.ref(plane))
        return SimpleNamespace(image=plane)


class TestStreamedProjection(unittest.TestCase):
    """max and min are reduced plane by plane, not by assembling the whole stack (1.4 GB for 83 planes of 2048x2048)."""

    def setUp(self):
        rng = np.random.default_rng(7)
        self.volume = rng.integers(0, 65535, size=(20, 6, 7), dtype=np.uint16)

    def test_max_equals_the_max_of_the_volume(self):
        out = z_projection(_VolumeFileStub(self.volume), 0, 0, projection='max')
        np.testing.assert_array_equal(out.image, np.max(self.volume, axis=0))
        self.assertEqual(out.image.dtype, np.uint16)
        self.assertEqual(out.reader, 'MaxProj')

    def test_min_equals_the_min_of_the_volume(self):
        out = z_projection(_VolumeFileStub(self.volume), 0, 0, projection='all-min')
        np.testing.assert_array_equal(out.image, np.min(self.volume, axis=0))
        self.assertEqual(out.reader, 'MinProj')

    def test_z_subset(self):
        out = z_projection(_VolumeFileStub(self.volume), 0, 0, projection='max', z_subset=[3, 4, 9])
        np.testing.assert_array_equal(out.image, np.max(self.volume[[3, 4, 9]], axis=0))

    def test_single_plane(self):
        out = z_projection(_VolumeFileStub(self.volume[:1]), 0, 0, projection='max')
        np.testing.assert_array_equal(out.image, self.volume[0])

    def test_does_not_modify_the_planes_of_the_reader(self):
        imf = _VolumeFileStub(self.volume)
        before = self.volume.copy()
        z_projection(imf, 0, 0, projection='max')
        np.testing.assert_array_equal(self.volume, before)

    def test_intensity_range_comes_from_the_projection(self):
        out = z_projection(_VolumeFileStub(self.volume), 0, 0, projection='max')
        self.assertEqual(out.intensity_range, [np.min(out.image), np.max(out.image)])

    def test_as_8bit(self):
        imf = _VolumeFileStub(self.volume)
        out = z_projection(imf, 0, 0, projection='max', as_8bit=True)
        expected = np.max(np.asarray([z_volume(imf, 0, 0, as_8bit=True)[i] for i in range(20)]), axis=0)
        np.testing.assert_array_equal(out.image, expected)
        self.assertEqual(out.image.dtype, np.uint8)

    def test_planes_of_different_dtype_are_promoted_like_the_volume(self):
        imf = _VolumeFileStub(self.volume)
        imf.volume = [self.volume[0].astype(np.uint8) % 200] + [p for p in self.volume[1:]]
        expected = np.max(np.asarray(imf.volume), axis=0)
        out = z_projection(imf, 0, 0, projection='max')
        np.testing.assert_array_equal(out.image, expected)
        self.assertEqual(out.image.dtype, expected.dtype)

    def test_float_planes_propagate_nan_like_numpy(self):
        vol = self.volume.astype(float)
        vol[5, 2, 3] = np.nan
        out = z_projection(_VolumeFileStub(vol), 0, 0, projection='max')
        np.testing.assert_array_equal(out.image, np.max(vol, axis=0))

    def test_empty_subset_raises(self):
        with self.assertRaises(FrameNotFoundError):
            z_projection(_VolumeFileStub(self.volume), 0, 0, projection='max', z_subset=[])

    def test_planes_of_different_shape_raise(self):
        imf = _VolumeFileStub(self.volume)
        imf.volume = [self.volume[0], self.volume[1][:3]]
        imf.n_zstacks = 2
        with self.assertRaises(FrameNotFoundError):
            z_projection(imf, 0, 0, projection='max')

    def test_only_a_couple_of_planes_are_alive_at_once(self):
        imf = _VolumeFileStub(self.volume)
        z_projection(imf, 0, 0, projection='max')
        self.assertLessEqual(imf.most_alive, 3)   # the volume of 20 planes keeps all of them

    def test_the_volume_still_holds_every_plane(self):
        imf = _VolumeFileStub(self.volume)
        z_volume(imf, 0, 0)
        self.assertEqual(imf.most_alive, 20)

    def test_other_projections_still_use_the_volume(self):
        for name, fn in (('mean', np.mean), ('std', np.std), ('median', np.median), ('sum', np.sum)):
            with self.subTest(name):
                out = z_projection(_VolumeFileStub(self.volume), 0, 0, projection=name)
                np.testing.assert_array_equal(out.image, fn(self.volume, axis=0))
