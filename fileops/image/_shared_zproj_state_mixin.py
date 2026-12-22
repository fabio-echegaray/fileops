import contextlib
import itertools
import logging
import signal
import threading
import time
from typing import TYPE_CHECKING

import numpy as np

import fileops
from fileops.image.exceptions import FrameNotFoundError, SharedStateTimeoutError
from fileops.image.ops import ZProjection, z_projection, zprojection_from_str

if TYPE_CHECKING:
    from fileops.image import ImageFile

# Longest wait for the lock that the render processes share. Its critical sections last a few round trips to the
# Manager, so waiting this long means that a process died while holding it: that raises an error instead of waiting
# for ever.
LOCK_TIMEOUT_S = 120


@contextlib.contextmanager
def _locked(lock):
    """Holds the shared lock inside a ``with`` block; it is released whatever the block raises."""
    if not lock.acquire(timeout=LOCK_TIMEOUT_S):
        raise SharedStateTimeoutError(f"the lock of the shared z-projection state was not available in "
                                      f"{LOCK_TIMEOUT_S} s; a render process probably died while holding it.")
    try:
        yield
    finally:
        lock.release()


def _stop_requested():
    is_exiting = getattr(fileops, "__THREAD_STOP_REQUESTED", None)
    return is_exiting is not None and is_exiting.is_set()


def exit_signal_handler(signum, frame):
    fileops.log.debug("Setting exiting event")
    if hasattr(fileops, "__THREAD_STOP_REQUESTED"):
        is_exiting = getattr(fileops, "__THREAD_STOP_REQUESTED")
        is_exiting.set()


def _projection_of(projection) -> ZProjection:
    """The projection that a request stands for: a name or a member of ZProjection, and max when it is none."""
    zprj = zprojection_from_str(projection) if isinstance(projection, str) else projection
    return zprj if isinstance(zprj, ZProjection) and zprj != ZProjection.UNSPECIFIED else ZProjection.MAX


class SharedStateZProjectionMixin:
    log: logging.Logger

    def __init__(self, *args, **kwargs):
        """
        Constructor of shared-data mixin
        The idea is to store z-projected images and requests to project the data in pickable, global variables.
        """
        super().__init__(*args, **kwargs)
        self.log.debug(f"Image file class created at {hex(id(self))}")

        # cache of images across different processes
        self._zcache_state = None
        self._zcache_priority = None
        self._zcache_lock = None
        self._zcache_semaphore = None
        self._zcache_thread = None

    def init_shared(self, s_lock, s_state_dict, s_list, s_semaphore):
        self._zcache_state = s_state_dict
        self._zcache_priority = s_list
        self._zcache_lock = s_lock
        self._zcache_semaphore = s_semaphore
        self._zcache_thread = None

    def _zprj_populate_state(self, projection='max', z_subset=None, as_8bit=False):
        self: ImageFile
        frames = self.frame_subset if self.frame_subset is not None else self.frames
        channels = self.channel_subset if self.channel_subset is not None else self.channels
        entries = dict()
        for f, c in itertools.product(frames, channels):
            key = f"f{f:05d}_c{c:02d}"
            entries[key] = {
                'state':         'empty',
                'waiting_since': None,
                'projection':    projection,
                'z_subset':      z_subset if z_subset is not None else self.z_subset,
                '8bit':          as_8bit,
                'image':         None
            }

        # Every key goes in under the lock and in two calls instead of one call per key: a process that finds a
        # half-filled state looks up a key that is not in it yet.
        with _locked(self._zcache_lock):
            if len(self._zcache_state) > 0 or len(self._zcache_priority) > 0:  # another process was first
                return
            self._zcache_state.update(entries)
            self._zcache_priority.extend(list(entries))

    def _zprj_thread(self):
        if self._zcache_thread is not None and self._zcache_thread.is_alive():
            return
        if len(self._zcache_priority) == 0:
            return

        self._zcache_thread = threading.Thread(
            target=_zproject,
            args=(self, self._zcache_state, self._zcache_priority, self._zcache_lock, self._zcache_semaphore)
        )
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, exit_signal_handler)
        self._zcache_thread.start()

    def _zprj_element(self, key):
        """State of a key in the shared structure; FrameNotFoundError if the key is not there."""
        ckeyelem = self._zcache_state.get(key)
        if ckeyelem is None:
            raise FrameNotFoundError(f"z-projection {key} is not in the shared state: its frame or channel was not "
                                     f"selected when the state was populated, or the state was reset meanwhile.")
        return ckeyelem

    def _zprj_planes(self, z_subset):
        """The z indices of a z_subset, in order; the whole stack when there is none."""
        return tuple(range(self.n_zstacks)) if z_subset is None else tuple(sorted(z_subset))

    def _zprj_holds(self, ckeyelem, projection, z_subset, as_8bit) -> bool:
        """Whether an entry of the shared state is (or will be) the projection that was asked for."""
        return (_projection_of(ckeyelem['projection']) == projection
                and self._zprj_planes(ckeyelem['z_subset']) == self._zprj_planes(z_subset)
                and bool(ckeyelem['8bit']) == bool(as_8bit))

    def z_projection(self, frame: int, channel: int, *args, projection='max', z_subset=None, as_8bit=False, **kwargs):
        """z-projection of one frame and channel.

        With the shared state, the projections of all the frames and channels are computed ahead for the arguments of
        the first request. A request for something else is computed here, and the state keeps its images for the
        requests that ask for what it holds.
        """
        self: ImageFile

        try:
            if hasattr(fileops, "__THREAD_STOP_REQUESTED"):
                is_exiting = getattr(fileops, "__THREAD_STOP_REQUESTED")
                if is_exiting.is_set():
                    self.log.debug("exiting...")
                    return None
        except AttributeError as e:
            return None

        if self._zcache_state is None or self._zcache_priority is None or self._zcache_lock is None:
            # no cache system is currently in place
            self.log.debug(f"no cache system is currently in place for doing z-projections "
                           f"when invoked for frame:{frame} channel:{channel}")
            mdiz = z_projection(self, frame, channel, projection=projection, z_subset=z_subset, as_8bit=as_8bit)
            return mdiz

        # a request that gives no projection asks for max, and one that gives no list of planes (a projection name is
        # not one: z_volume would iterate its characters) for the planes of the file
        projection = _projection_of(projection)
        if z_subset is None or isinstance(z_subset, str):
            z_subset = self.z_subset

        self.log.debug(f"z_projection frame:{frame} channel:{channel} "
                       f"deque_len:{len(self._zcache_priority)} "
                       f"state_len:{len(self._zcache_state)}")
        if len(self._zcache_state) == 0:
            self.log.debug("populating z-projection state structure for the first time.")
            self._zprj_populate_state(projection=projection, z_subset=z_subset, as_8bit=as_8bit)

        self._zprj_thread()

        key = f"f{frame:05d}_c{channel:02d}"
        with _locked(self._zcache_lock):
            ckeyelem = self._zprj_element(key)

        if not self._zprj_holds(ckeyelem, projection, z_subset, as_8bit):
            self.log.debug(f"z-projection of frame:{frame} channel:{channel} is not the one that the shared state "
                           f"computes ({ckeyelem['projection']}, z_subset {ckeyelem['z_subset']}, "
                           f"8bit {ckeyelem['8bit']}); computing it here.")
            return z_projection(self, frame, channel, projection=projection, z_subset=z_subset, as_8bit=as_8bit)

        if ckeyelem['state'] == 'done':
            self.log.debug(f"retrieving z-projection that was already done for frame:{frame} channel:{channel}.")
            mdi = ckeyelem['image']
            # erase image in state to preserve memory
            ckeyelem['image'] = None
            ckeyelem['state'] = 'used'

            with _locked(self._zcache_lock):
                self._zcache_state[key] = ckeyelem

            return mdi
        elif ckeyelem['state'] == 'empty':
            # move key to beginning of priority list, re-adding it if it was
            # evicted by the worker's cleanup (see "freeing image at key=...")
            with _locked(self._zcache_lock):
                if key in self._zcache_priority:
                    self._zcache_priority.remove(key)
                self._zcache_priority.insert(0, key)
            self._zprj_thread()

        if ckeyelem['state'] == 'calculating' or ckeyelem['state'] == 'empty':
            self.log.debug(f"z-projection currently being computed for frame:{frame} channel:{channel}. "
                           f"Waiting for z-projected image to be ready.")
            timeout_s = 120
            t_start = time.time()
            t_end = time.time()
            state = ckeyelem['state']
            while t_end - t_start < timeout_s and state in ['calculating', 'empty']:
                if hasattr(fileops, "__THREAD_STOP_REQUESTED"):
                    is_exiting = getattr(fileops, "__THREAD_STOP_REQUESTED")
                    if is_exiting.is_set():
                        self.log.debug("exiting from calculation loop...")
                        return None

                self.log.spam(
                    f"not yet... frame:{frame} channel:{channel} ∆T:{t_end - t_start:0.1f}({timeout_s}) state:{state}")
                time.sleep(0.05)
                ckeyelem = self._zprj_element(key)
                state = ckeyelem['state']
                t_end = time.time()

            ckeyelem = self._zprj_element(key)
            if ckeyelem['image'] is not None:
                mdi = ckeyelem['image']

                # erase image in state to preserve memory
                ckeyelem['image'] = None
                with _locked(self._zcache_lock):
                    ckeyelem['state'] = 'used'
                    self._zcache_state[key] = ckeyelem

                return mdi
            else:
                reason = ckeyelem.get('error') or f"not ready after {timeout_s} s"
                raise FrameNotFoundError(f"z-projection of frame {frame} channel {channel} is not available "
                                         f"(state {ckeyelem['state']}: {reason}).")
        else:
            self.log.debug(f"Not able to retrieve z-projection. Current state {ckeyelem['state']}")
            reason = ckeyelem.get('error') or ("it was already retrieved" if ckeyelem['state'] == 'used'
                                               else "no reason was reported")
            raise FrameNotFoundError(f"z-projection of frame {frame} channel {channel} is not available "
                                     f"(state {ckeyelem['state']}: {reason}).")


def _zproject(image_file, zstate, priority, lock, sem):
    if not sem.acquire(blocking=False):
        image_file.log.debug("failed attempt to run _zproject thread.")
        return
    image_file.log.debug("starting _zproject thread.")
    try:
        _zproject_loop(image_file, zstate, priority, lock)
    except Exception as e:
        import traceback
        # the thread must not die without telling why; the consumers give up on their own after their timeout
        image_file.log.exception("_zproject thread stopped by an unexpected error.")
        image_file.log.error(e)
        image_file.log.error(traceback.print_exc())

    finally:
        image_file.log.debug("bye")
        sem.release()  # a permit that is not given back is lost until the shared state is recreated


def _zproject_loop(image_file, zstate, priority, lock):
    while len(priority) > 0:
        if _stop_requested():
            image_file.log.debug("_zproject thread exiting...")
            return

        image_file.log.debug(f"Z-project thread loop with objs at memory addresses: "
                             f"s_lock({hex(id(lock))}), s_state({hex(id(zstate))}), s_queue({hex(id(priority))}). "
                             f"Queue len(priority) = {len(priority)}.")

        # wait if too many images are waiting in the queue to being used
        with _locked(lock):
            imgs_done = np.sum([1 for key, item in zstate.items() if item['state'] == 'done'])
        while imgs_done >= 20:
            if _stop_requested():
                image_file.log.debug("_zproject thread exiting...")
                return

            with _locked(lock):
                keys_waiting = [key for key, item in zstate.items() if item['state'] == 'done']

            image_file.log.debug(f"Z-project thread loop will wait for images to be consumed. "
                                 f"Currently there are {imgs_done} images in queue out of  list of {len(priority)}. "
                                 f"Keys waiting: {keys_waiting}")
            time.sleep(0.25)

            with _locked(lock):
                imgs_done = np.sum([1 for key, item in zstate.items() if item['state'] == 'done'])

                # cleanup unused images if they have waited for too long
                curr_time = time.time()
                for key in keys_waiting:
                    ckeyelem = zstate.get(key)
                    if ckeyelem is None or ckeyelem['state'] != 'done':  # consumed or reset in the meantime
                        continue
                    s_time = ckeyelem["waiting_since"]
                    if s_time is None:
                        continue
                    if curr_time - s_time > 20:  # 20 second to wait for an image to be consumed
                        image_file.log.debug(f"freeing image at key={key}")
                        if key in priority:
                            priority.remove(key)
                        ckeyelem["state"] = "empty"
                        ckeyelem["image"] = None
                        ckeyelem["waiting_since"] = None
                        zstate[key] = ckeyelem

        with _locked(lock):
            try:
                zkey = priority.pop(0)
            except IndexError:  # length of deque was zero even after checking the condition in the while loop! concurrency at its best!
                continue

            ckeyelem = zstate.get(zkey)
            if ckeyelem is None:
                image_file.log.warning(f"z-projection {zkey} was queued but is not in the shared state; skipping it.")
                continue
            image_file.log.debug(f"Z-project thread loop dealing with state: {ckeyelem['state']} for key {zkey}.")
            calculate = ckeyelem['state'] == 'empty'
            if calculate:
                ckeyelem['state'] = 'calculating'
                zstate[zkey] = ckeyelem

        if calculate:
            fr, ch = map(lambda s: int(s[1:]), zkey.split('_'))
            # whatever happens to the projection, the key leaves 'calculating': a consumer is waiting for it
            ckeyelem['state'] = 'fail'
            try:
                ckeyelem['image'] = z_projection(image_file, frame=fr, channel=ch,
                                                 projection=ckeyelem['projection'],
                                                 z_subset=ckeyelem['z_subset'],
                                                 as_8bit=ckeyelem['8bit'])
                ckeyelem['state'] = 'done'
                ckeyelem["waiting_since"] = time.time()
            except FrameNotFoundError as e:
                ckeyelem['error'] = f"{e.__class__.__name__}: {e}"
            except Exception as e:
                image_file.log.exception(f"z-projection of frame {fr} channel {ch} failed.")
                ckeyelem['error'] = f"{e.__class__.__name__}: {e}"
            finally:
                with _locked(lock):
                    zstate[zkey] = ckeyelem
        del zkey
