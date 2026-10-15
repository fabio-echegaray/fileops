class FrameNotFoundError(IndexError):
    pass


class SharedStateTimeoutError(RuntimeError):
    """The lock shared by the render processes could not be acquired in time.

    Nothing holds it that long unless a process died while holding it, so this is raised instead of waiting for ever.
    """
