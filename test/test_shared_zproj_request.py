import unittest

import numpy as np

from fileops.image.ops import ZProjection
from ._zproj_fakes import FakeStack, SharedStateCase

STACK = dict(n_frames=5, n_channels=1, n_z=4)  # the planes of frame 1, channel 0 hold 100, 101, 102 and 103


def value(mdi):
    return int(mdi.image[0, 0])


class TestZProjectionWithoutTheCache(unittest.TestCase):
    """z_projection() gives the projection and the planes that it is asked for (FileOps #82)."""

    def test_the_z_subset_is_honoured(self):
        imf = FakeStack(**STACK)

        self.assertEqual(value(imf.z_projection(1, 0, z_subset=[0, 1])), 101)

    def test_the_projection_is_honoured(self):
        imf = FakeStack(**STACK)

        self.assertEqual(value(imf.z_projection(1, 0, projection='min')), 100)


class TestZProjectionWithTheCache(SharedStateCase):
    """The shared state computes the projection of every frame and channel for the first request. A request for
    something else is computed by whoever asks and leaves the images of the state where they are (FileOps #82)."""

    def stack_filled_for_max(self):
        imf = self.make_stack(**STACK)
        imf.z_projection(0, 0)
        imf._zcache_thread.join(timeout=15)
        return imf

    def test_the_projection_is_honoured(self):
        imf = self.make_stack(**STACK)

        self.assertEqual(value(imf.z_projection(1, 0, projection='min')), 100)

    def test_the_z_subset_is_honoured(self):
        imf = self.make_stack(**STACK)

        self.assertEqual(value(imf.z_projection(1, 0, z_subset=[0, 1])), 101)

    def test_the_state_is_filled_for_the_first_request(self):
        imf = self.make_stack(**STACK)
        request = dict(projection='min', z_subset=[1, 2])

        imf.z_projection(0, 0, **request)
        imf._zcache_thread.join(timeout=15)

        self.assertEqual(self.state['f00001_c00']['state'], 'done')
        self.assertEqual(value(self.state['f00001_c00']['image']), 101)  # min of the planes 1 and 2
        self.assertEqual(value(imf.z_projection(1, 0, **request)), 101)
        self.assertEqual(self.state['f00001_c00']['state'], 'used')  # it came from the state

    def test_a_request_for_something_else_leaves_the_state_alone(self):
        imf = self.stack_filled_for_max()

        self.assertEqual(value(imf.z_projection(1, 0, projection='min')), 100)
        self.assertEqual(self.state['f00001_c00']['state'], 'done')  # not taken

        self.assertEqual(value(imf.z_projection(1, 0)), 103)  # still there for a request that matches it
        self.assertEqual(self.state['f00001_c00']['state'], 'used')

    def test_the_same_request_in_other_words_comes_from_the_state(self):
        imf = self.stack_filled_for_max()
        requests = (dict(projection='all-max'), dict(projection=ZProjection.MAX), dict(z_subset=range(4)),
                    dict(z_subset={3, 2, 1, 0}))

        for frame, request in enumerate(requests, start=1):
            with self.subTest(request=request):
                self.assertEqual(value(imf.z_projection(frame, 0, **request)), imf.expected(frame, 0))
                self.assertEqual(self.state[f'f{frame:05d}_c00']['state'], 'used')

    def test_as_8bit_is_honoured(self):
        imf = self.stack_filled_for_max()

        self.assertEqual(imf.z_projection(1, 0, as_8bit=True).image.dtype, np.uint8)
        self.assertEqual(self.state['f00001_c00']['state'], 'done')  # the state holds the original bit depth

    def test_what_is_not_a_projection_or_a_list_of_planes_asks_for_the_defaults(self):
        """An image pipeline that is not given a list of planes passes z_subset='all', a name and not planes."""
        imf = self.make_stack(**STACK)

        self.assertEqual(value(imf.z_projection(1, 0, projection='max', z_subset='all')), 103)
        self.assertEqual(value(imf.z_projection(2, 0, projection=None)), 203)
        self.assertEqual(value(imf.z_projection(3, 0, projection='all-mx')), 303)  # a name that is not one


if __name__ == '__main__':
    unittest.main()
