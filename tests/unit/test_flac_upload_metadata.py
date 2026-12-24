# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2024-2026 Calibre-Web-NextGen contributors
# SPDX-License-Identifier: GPL-3.0-or-later

from io import BytesIO
from pathlib import Path

import pytest
from mutagen.flac import FLAC, Picture
from mutagen.id3 import PictureType
from PIL import Image

from cps import uploader

pytestmark = pytest.mark.unit

# 20 ms of silent mono audio with title and artist tags and no picture block.
FLAC_FIXTURE = Path(__file__).parents[1] / "fixtures" / "metadata" / "coverless.flac"


@pytest.mark.parametrize("with_cover", [False, True], ids=["without-cover", "with-cover"])
def test_upload_reads_flac_metadata(tmp_path, babel_request_app, with_cover):
    source = tmp_path / "upload.flac"
    source.write_bytes(FLAC_FIXTURE.read_bytes())
    if with_cover:
        image = BytesIO()
        Image.new("RGB", (4, 4), "white").save(image, format="JPEG")
        picture = Picture()
        picture.type = PictureType.COVER_FRONT
        picture.mime = "image/jpeg"
        picture.width = picture.height = 4
        picture.depth = 24
        picture.data = image.getvalue()
        audio = FLAC(source)
        audio.add_picture(picture)
        audio.save()

    with babel_request_app.test_request_context():
        metadata = uploader.process(str(source), "Filename title", ".flac", None)

    assert metadata.title == "Embedded Title"
    assert metadata.author == "Embedded Author"
    if with_cover:
        assert Path(metadata.cover).read_bytes() == picture.data
    else:
        assert metadata.cover is None
        assert not (tmp_path / "cover.jpg").exists()
