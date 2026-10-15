import unittest
from unittest import mock

import fileops


class TestResetSharedState(unittest.TestCase):
    """reset_shared_state() runs between two renders of a batch, when no worker is alive (FileOps #74)."""

    def test_reset_replaces_a_leaked_lock_and_the_lost_semaphore_permits(self):
        lock, state, priority, sem = fileops.get_shared_state()
        lock.acquire()  # as left by a worker that was killed while holding it
        permits = 0
        while sem.acquire(blocking=False):  # as lost by projection threads of killed workers
            permits += 1
        state['f00000_c00'] = {'state': 'used'}
        priority.append('f00001_c00')

        try:
            fileops.reset_shared_state()
            new_lock, new_state, new_priority, new_sem = fileops.get_shared_state()

            self.assertTrue(new_lock.acquire(timeout=5), "the render after the reset would wait for the lock for ever")
            new_lock.release()
            self.assertTrue(new_sem.acquire(blocking=False), "the render after the reset would have no projection thread")
            new_sem.release()
            self.assertEqual(len(new_state), 0)
            self.assertEqual(len(new_priority), 0)
        finally:
            lock.release()
            for _ in range(permits):
                sem.release()

    def test_reset_before_the_shared_state_exists_does_nothing(self):
        with mock.patch.object(fileops, '_manager', None):
            fileops.reset_shared_state()  # must not start a manager nor raise
            self.assertIsNone(fileops._manager)


if __name__ == '__main__':
    unittest.main()
