import copy
from collections import deque

from fileops.image._base import ImageFileBase
from fileops.image._shared_zproj_state_mixin import _projection_of
from fileops.image.exceptions import NotServedError
from fileops.image.image_file import ImageFile

# what a facade keeps of an ImageFile: the metadata that every reader declares, and the selections of the cfg file
KEPT = (*ImageFileBase.__annotations__, 'frame_subset', 'channel_subset', 'z_subset')


def projection_key(imf, frame, channel, projection='max', z_subset=None):
    """What identifies the image that ``imf.z_projection()`` is asked for; it is the same for an ImageFile and its facade.

    The projection is read as the shared state of the render workers reads it (max when it is not one), and the planes
    are those of the request, or of the file when the request gives no list of them (a name, such as the 'all' that an
    image pipeline passes, is not one)."""
    if z_subset is None or isinstance(z_subset, str):
        z_subset = getattr(imf, 'z_subset', None)
    return frame, channel, _projection_of(projection), imf._zprj_planes(z_subset)


def _pointing_to(facade, processor):
    """A copy of a processor that points to the facade: the original points to the ImageFile that it was added to, and a
    pickle of it would carry that ImageFile along."""
    processor = copy.copy(processor)
    if hasattr(processor, 'imf'):
        processor.imf = facade
    return processor


def _planes_text(planes):
    if planes and planes == tuple(range(planes[0], planes[-1] + 1)):
        return f"{planes[0]}..{planes[-1]}"
    return str(list(planes))


class ImageFileFacade(ImageFile):
    """What a render worker gets instead of an ImageFile (FileOps #83).

    It has the metadata and the processors of the ImageFile, and the images that the reader in the parent read for it
    (``serve``). It has no file to read, so its own part of a pickle is light whatever the format (the state of its
    processors goes along), and a read that was not done for it raises NotServedError instead of opening the file.
    """

    def __init__(self, imf: ImageFile):
        for name in KEPT:
            if hasattr(imf, name):
                setattr(self, name, getattr(imf, name))
        self.processing_deque = deque(_pointing_to(self, processor) for processor in imf.processing_deque)
        self._served = {}
        super(ImageFile, self).__init__()  # the shared state of the render workers, empty

    def serve(self, images):
        """Hands it the images that the reader read for the frame to render, as ``{projection_key(...): MetadataImage}``;
        the ones that it had are dropped."""
        self._served = dict(images)

    def z_projection(self, frame: int, channel: int, *args, projection='max', z_subset=None, skip_proc=False,
                     as_8bit=False):
        if as_8bit:
            raise NotServedError(f"the facade of {self.image_path} serves the images that the reader sent, "
                                 f"which are not 8-bit ones.")
        key = projection_key(self, frame, channel, projection, z_subset)
        if key not in self._served:
            _, _, projection, planes = key
            raise NotServedError(f"the facade of {self.image_path} was not given the {projection.name.lower()} "
                                 f"projection of frame {frame}, channel {channel} over the planes "
                                 f"{_planes_text(planes)}; it holds {len(self._served)} image(s) and cannot read "
                                 f"the file.")
        mdiz = self._served[key]
        if not skip_proc:
            for proc in self.processing_deque:
                mdiz = proc.process(mdiz)
        return mdiz

    def _image(self, plane, row=0, col=0, fid=0):
        raise NotServedError(f"the facade of {self.image_path} cannot read the plane {plane}: a render worker has no "
                             f"file, so the reader in the parent has to send what the render needs.")
