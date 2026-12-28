from kb import picture_requests
from kb.drawing_names import author_icon
from ops.product_media import _role
from ops.schematic_source import drawings


def test_author_thumbnail_is_not_a_schematic_source():
    prefix = "https://example.org/images/"
    image, pdf = prefix + "board@2x.png", prefix + "board.pdf"
    for name in ["@artist.webp", "%40artist.JPG"]:
        icon = prefix + name
        text = f'## 原理图\n<img src="{icon}" width="5%">\n![]({image})\n[PDF]({pdf})'
        assert drawings(text, "image") == {image}
        assert drawings(text, "pdf") == {pdf}
        assert _role("image", "原理图", "", False, False, name) == "illustration"
        old = {"role": "schematic", "media": {"role": "schematic", "filename": name}}
        assert not picture_requests._eligible(old, "schematic", set(), "")
    assert not author_icon(image)
    assert not author_icon("/@user/schematic.png")
