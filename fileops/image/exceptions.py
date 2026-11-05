class FrameNotFoundError(IndexError):
    pass


class NotServedError(RuntimeError):
    """The facade of an ImageFile was asked for an image that it was not given, or to read a file that it does not have.

    It is not a FrameNotFoundError: a missing frame is skipped by the renderer, and this is a read that the reader in the
    parent did not do, which has to show up.
    """


class SharedStateTimeoutError(RuntimeError):
    """The lock shared by the render processes could not be acquired in time.

    Nothing holds it that long unless a process died while holding it, so this is raised instead of waiting for ever.
    """
