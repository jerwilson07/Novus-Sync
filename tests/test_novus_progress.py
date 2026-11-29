import unittest
from novus_progress import NAMES, segment_png, style_progress

class NovusProgressTests(unittest.TestCase):
    def setUp(self):
        self.emojis={name:f"<:{name}:1234567890123456789>" for name in NAMES}

    def test_partial_and_complete(self):
        self.assertEqual(style_progress("🟩🟩⬛ **2/3 vouches**",self.emojis),
            self.emojis["nvp_gl"]+self.emojis["nvp_gm"]+self.emojis["nvp_er"]+" **2/3 vouches**")
        self.assertEqual(style_progress("🟩🟩🟩 **3/3 vouches**",self.emojis),
            self.emojis["nvp_cl"]+self.emojis["nvp_cm"]+self.emojis["nvp_cr"]+" **3/3 vouches**")
        self.assertEqual(style_progress("⬛⬛⬛ **0/3 vouches**",self.emojis),
            self.emojis["nvp_el"]+self.emojis["nvp_em"]+self.emojis["nvp_er"]+" **0/3 vouches**")

    def test_fallback_and_non_progress_text(self):
        text="🟩⬛ **1/2**"
        self.assertEqual(style_progress(text,{}),text)
        self.assertEqual(style_progress(text,self.emojis,limit=20),text)
        self.assertEqual(style_progress("Note 🟩⬛ **1/2**",self.emojis),"Note 🟩⬛ **1/2**")

    def test_segment_assets(self):
        from PIL import Image
        import io
        for name in NAMES:
            image=Image.open(io.BytesIO(segment_png(*name[-2:])))
            self.assertEqual(image.size,(128,128))
            self.assertEqual(image.mode,"RGBA")
            self.assertEqual(image.getpixel((64,0))[3],0)
            self.assertEqual(image.getpixel((64,64))[3],255)
