import unittest
from unittest import mock

from fileops.image import _shared_zproj_state_mixin as mixin
from fileops.image.exceptions import FrameNotFoundError
from ._zproj_fakes import SharedStateCase, N_PERMITS


class TestZProjectProducerThread(SharedStateCase):
    """The background projection must neither die with its key in 'calculating' nor take a semaphore permit with it
    (FileOps #73): the consumers wait for the key, and lost permits are lost for the rest of the batch."""

    def run_producer(self, imf):
        imf._zprj_populate_state()
        mixin._zproject(imf, self.state, self.priority, self.lock, self.sem)  # returns when the queue is empty

    def test_failing_projection_marks_its_key_fail_and_the_thread_goes_on(self):
        imf = self.make_stack(n_frames=3, failing_frames=[1])

        self.run_producer(imf)

        self.assertEqual(self.state['f00001_c00']['state'], 'fail')
        self.assertIn('boom', self.state['f00001_c00']['error'])
        self.assertEqual(self.state['f00000_c00']['state'], 'done')
        self.assertEqual(self.state['f00002_c01']['state'], 'done')
        self.assertEqual(len(self.priority), 0)
        self.assertTrue(self.lock_is_free())
        self.assertEqual(self.free_permits(), N_PERMITS)

    def test_permit_is_returned_when_the_thread_dies(self):
        imf = self.make_stack()
        imf._zprj_populate_state()

        with mock.patch.object(mixin, '_zproject_loop', side_effect=RuntimeError("dead")):
            mixin._zproject(imf, self.state, self.priority, self.lock, self.sem)  # must not raise

        self.assertEqual(self.free_permits(), N_PERMITS)

    def test_queued_key_missing_from_the_state_does_not_leak_the_lock(self):
        imf = self.make_stack(n_frames=2)
        imf._zprj_populate_state()
        self.priority.insert(0, 'f00099_c00')  # e.g. left over from a state that was reset

        mixin._zproject(imf, self.state, self.priority, self.lock, self.sem)

        self.assertTrue(self.lock_is_free())
        self.assertEqual(self.free_permits(), N_PERMITS)
        self.assertEqual(self.state['f00001_c01']['state'], 'done')

    def test_consumer_is_told_why_the_projection_failed(self):
        imf = self.make_stack(n_frames=3, failing_frames=[1])

        with self.assertRaises(FrameNotFoundError) as ctx:
            imf.z_projection(1, 0)

        self.assertIn('boom', str(ctx.exception))
        # the frames after the failing one are still served
        self.assertEqual(int(imf.z_projection(2, 1).image[0, 0]), imf.expected(2, 1))


if __name__ == '__main__':
    unittest.main()
