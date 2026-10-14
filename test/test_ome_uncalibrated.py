import unittest

from ome_types.model import OME, Image, Pixels, Channel
from ome_types.model import Pixels_DimensionOrder, PixelType

from fileops.image._ome import ome_image_info


class TestUncalibratedOme(unittest.TestCase):
    def test_missing_physical_size_falls_back_to_one(self):
        """OME without PhysicalSizeX/Y used to crash with float(None)."""
        px = Pixels(id="Pixels:0", dimension_order=Pixels_DimensionOrder.XYZCT, type=PixelType.UINT16,
                    size_x=4, size_y=4, size_z=1, size_c=1, size_t=1, channels=[Channel(id="Channel:0:0")],
                    time_increment=1.0)
        nfo = ome_image_info(Image(id="Image:0", pixels=px))
        self.assertEqual(nfo["pixel_size"], (1.0, 1.0))
        self.assertEqual(nfo["pix_per_um"], (1.0, 1.0))


if __name__ == '__main__':
    unittest.main()
