import multiprocessing
import threading
import time
import unittest
from unittest import mock

from fileops.image import _shared_zproj_state_mixin as mixin
from fileops.image.exceptions import FrameNotFoundError
from ._zproj_fakes import FakeStack, SharedStateCase, run_in_thread


class TestLockedHelper(unittest.TestCase):

    def test_lock_is_released_when_the_block_raises(self):
        lock = threading.Lock()
        with self.assertRaises(KeyError):
            with mixin._locked(lock):
                raise KeyError("f00002_c00")
        self.assertTrue(lock.acquire(blocking=False))

    def test_lock_that_is_never_released_raises_instead_of_waiting_for_ever(self):
        from fileops.image.exceptions import SharedStateTimeoutError
        lock = threading.Lock()
        lock.acquire()
        with mock.patch.object(mixin, 'LOCK_TIMEOUT_S', 0.2):
            t0 = time.time()
            with self.assertRaises(SharedStateTimeoutError):
                with mixin._locked(lock):
                    self.fail("the block must not run")
        self.assertLess(time.time() - t0, 5)


class TestZProjectionLock(SharedStateCase):
    """The lock that the render processes share must never stay held, nor be waited on for ever (FileOps #72).

    The deadlock seen in a parallel render: a process that found the state only half filled by another one looked up
    a key that was not there yet; the KeyError flew between acquire() and release() and every process waited for
    the lock for ever.
    """

    def test_unscheduled_frame_raises_frame_not_found_and_leaves_the_lock_free(self):
        imf = self.make_stack(n_frames=4)
        imf.frame_subset = [0, 1]  # only these frames are scheduled
        with self.assertRaises(FrameNotFoundError):
            imf.z_projection(3, 0)
        self.assertTrue(self.lock_is_free())

    def test_state_is_never_seen_half_filled(self):
        n_frames = 3000  # filling the state key by key takes long enough for another process to arrive in the middle
        first = self.make_stack(n_frames=n_frames)
        late = self.make_stack(n_frames=n_frames)

        def first_request():
            try:
                first.z_projection(0, 0)
            except BaseException:  # what happens to this request is not what the test is about
                pass

        threading.Thread(target=first_request, daemon=True).start()
        deadline = time.time() + 60
        while len(self.state) == 0 and time.time() < deadline:
            time.sleep(0.001)
        # the other process looks up the key that is written last
        finished, out = run_in_thread(late.z_projection, n_frames - 1, 1, timeout=30)

        self.assertTrue(finished, "the request is blocked: the lock was leaked")
        self.assertNotIsInstance(out, BaseException)
        self.assertEqual(int(out.image[0, 0]), late.expected(n_frames - 1, 1))
        self.assertEqual(len(self.state), n_frames * 2)
        queued = self.priority[:]
        self.assertEqual(len(set(queued)), len(queued), "keys were queued more than once")
        self.assertTrue(self.lock_is_free())

    def test_leaked_lock_makes_the_request_fail_instead_of_hanging(self):
        from fileops.image.exceptions import SharedStateTimeoutError
        imf = self.make_stack()
        self.lock.acquire()  # as left by a process that was killed while holding it
        try:
            with mock.patch.object(mixin, 'LOCK_TIMEOUT_S', 1):
                finished, out = run_in_thread(imf.z_projection, 0, 0, timeout=30)
        finally:
            self.lock.release()
        self.assertTrue(finished, "the request waits for the lock for ever")
        self.assertIsInstance(out, SharedStateTimeoutError)


def _project_in_worker(imf, frames, shared, results):
    imf.init_shared(*shared)
    for frame in frames:
        results.put((frame, [int(imf.z_projection(frame, ch).image[0, 0]) for ch in sorted(imf.channels)]))


class TestZProjectionAcrossProcesses(SharedStateCase):

    def test_spawned_workers_share_one_state(self):
        n_frames, n_workers = 24, 4
        ctx = multiprocessing.get_context("spawn")
        imf = FakeStack(n_frames=n_frames)
        results = ctx.Queue()
        workers = [ctx.Process(target=_project_in_worker,
                               args=(imf, list(range(w, n_frames, n_workers)), self.shared(), results), daemon=True)
                   for w in range(n_workers)]
        for w in workers:
            w.start()
        try:
            out = dict(results.get(timeout=120) for _ in range(n_frames))  # queue.Empty if a worker hangs or dies
        finally:
            for w in workers:
                w.join(timeout=30)
                if w.is_alive():
                    w.terminate()

        self.assertEqual(out, {fr: [imf.expected(fr, ch) for ch in (0, 1)] for fr in range(n_frames)})
        self.assertTrue(self.lock_is_free())
        self.assertEqual(self.free_permits(), 4)


if __name__ == '__main__':
    unittest.main()
