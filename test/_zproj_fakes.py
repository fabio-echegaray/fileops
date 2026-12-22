"""Stand-ins for testing the z-projection state that the render processes share (SharedStateZProjectionMixin)."""
import multiprocessing
import threading
import unittest
from types import SimpleNamespace

import numpy as np

import fileops
from fileops.image._shared_zproj_state_mixin import SharedStateZProjectionMixin
from fileops.logger import get_logger

N_PERMITS = 4


class FakeStack(SharedStateZProjectionMixin):
    """The part of an ImageFile that the shared-state mixin relies on, with planes in memory.

    The max projection of frame t, channel c is an image filled with 100 * t + 10 * c + (n_z - 1).
    """
    log = get_logger(name='fake-stack')

    def __init__(self, n_frames=4, n_channels=2, n_z=3, size=8, failing_frames=()):
        super().__init__()
        self.frames = list(range(n_frames))
        self.channels = set(range(n_channels))
        self.n_zstacks = n_z
        self.size = size
        self.failing_frames = set(failing_frames)  # frames whose planes cannot be read
        self.frame_subset = None
        self.channel_subset = None
        self.z_subset = None
        self.pix_per_um = self.um_per_pix = 1.0
        self.width = self.height = size

    def ix_at(self, c, z, t):
        return (t, c, z)

    def plane_at(self, c, z, t):
        return (t, c, z)

    def _image(self, plane):
        t, c, z = plane
        if t in self.failing_frames:
            raise OSError(f"boom at frame {t}")
        return SimpleNamespace(image=np.full((self.size, self.size), 100 * t + 10 * c + z, dtype=np.uint32))

    def expected(self, frame, channel):
        return 100 * frame + 10 * channel + (self.n_zstacks - 1)


class SharedStateCase(unittest.TestCase):
    """A Manager with the four shared objects of fileops.get_shared_state(), of its own for each test."""

    def setUp(self):
        self.manager = multiprocessing.Manager()
        self.lock = self.manager.Lock()
        self.state = self.manager.dict()
        self.priority = self.manager.list()
        self.sem = self.manager.Semaphore(N_PERMITS)
        self.stacks = []

    def tearDown(self):
        # the projection threads run until the queue is empty; ask them to leave before the Manager goes away
        stop = getattr(fileops, "__THREAD_STOP_REQUESTED")
        stop.set()
        try:
            for imf in self.stacks:
                if imf._zcache_thread is not None:
                    imf._zcache_thread.join(timeout=15)
        finally:
            stop.clear()
            self.manager.shutdown()

    def shared(self):
        return self.lock, self.state, self.priority, self.sem

    def make_stack(self, **kwargs) -> FakeStack:
        imf = FakeStack(**kwargs)
        imf.init_shared(*self.shared())
        self.stacks.append(imf)
        return imf

    def lock_is_free(self, timeout=5) -> bool:
        if not self.lock.acquire(timeout=timeout):
            return False
        self.lock.release()
        return True

    def free_permits(self) -> int:
        """Number of semaphore permits that are available (they are given back)."""
        n = 0
        while self.sem.acquire(blocking=False):
            n += 1
        for _ in range(n):
            self.sem.release()
        return n


def run_in_thread(fn, *args, timeout=30):
    """Calls fn in a thread that cannot keep the test alive; returns (finished, result or exception)."""
    out = {}

    def target():
        try:
            out['result'] = fn(*args)
        except BaseException as e:
            out['result'] = e

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(timeout)
    return not t.is_alive(), out.get('result')
