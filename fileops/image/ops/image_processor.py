from __future__ import annotations

from typing import TYPE_CHECKING

from fileops import get_logger

if TYPE_CHECKING:
    from fileops.image import MetadataImage, ImageFile


class ImageProcessor:
    """ base class for image processing operations on ImageFile """
    log = get_logger(name='ImageProcessor')
    imf: ImageFile

    def on_added(self, imf: ImageFile):
        raise NotImplementedError

    def process(self, mdi: MetadataImage, *args, **kwargs) -> 'MetadataImage':
        raise NotImplementedError

    def needs_prepass(self) -> bool:
        """Whether the processor needs every frame of the movie before it processes the first one: a pre-pass that
        hands it the frames (``prepass()``) and then says that they are all there (``prepass_done()``)."""
        return False

    def prepass(self, mdi: MetadataImage):
        """Takes a frame of the pre-pass, as ``process()`` would get it."""

    def prepass_done(self):
        """The pre-pass handed every frame that it could read to the processors that need them."""
