"""What Gerry can do with a deck beyond its words: see every element, look at a
slide, remove anything, copy pictures between decks, and change the theme where
the deck is.

The deck in fixtures/slides_deck.json is the structure Google's Slides API
returned for a real three-slide deck (text, two pictures, filled shapes, a
line, a table and a group), with its picture addresses replaced. Google calls
are stubbed; grants and dispatch are real.
"""
from __future__ import annotations

import copy
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from services import drive_edit
from services import google_service as gs
from services.agent import tools
from services.decks import deck_elements, retheme, slide_images
from services.decks.slide_edit import SlideEditError
from services.decks.theme import DEFAULT_THEME

DECK = json.loads((Path(__file__).parent / "fixtures" / "slides_deck.json").read_text(encoding="utf-8"))
P = DEFAULT_THEME.palette


def _hex(colour: dict) -> str:
    return retheme.to_hex(colour["rgbColor"])


def _by_id(requests: list[dict], object_id: str) -> list[dict]:
    return [r for r in requests if next(iter(r.values())).get("objectId") == object_id]


@pytest.fixture
def google(monkeypatch):
    """A deck in Google's hands: reads return it, writes are recorded."""
    sent: list[tuple[str, list[dict]]] = []
    decks = {"DECK": copy.deepcopy(DECK), "SOURCE": copy.deepcopy(DECK)}

    async def meta(file_id):
        return {"mimeType": drive_edit.SLIDES_MIME, "name": "Housing assembly guide"}

    monkeypatch.setattr(drive_edit, "_meta", meta)
    monkeypatch.setattr(drive_edit, "write_access_missing", lambda: None)
    monkeypatch.setattr(gs, "slides_get", lambda fid, fields=None: decks[fid])
    monkeypatch.setattr(gs, "slides_batch", lambda fid, requests: sent.append((fid, requests)) or [])
    monkeypatch.setattr(gs, "slides_delete_object", lambda fid, oid: sent.append((fid, [{"deleteObject": {"objectId": oid}}])))

    async def theme(_db):
        return DEFAULT_THEME, []

    monkeypatch.setattr("services.decks.drive_theme.get_deck_theme", theme)
    return sent


# ── seeing what is on a slide ─────────────────────────────────────────────────

def test_every_element_is_listed_not_only_the_text():
    by_slide = [deck_elements.describe_page(page) for page in DECK["slides"]]
    lines = [line for item in by_slide[2] for line in tools._deck_element_lines(item)]

    # The slide that used to read as "a title and nothing else".
    assert [(i["object_id"], i["kind"]) for i in by_slide[1]] == [
        ("s_pics_title", "text"), ("img_logo", "picture"), ("img_photo", "picture"),
    ]
    logo = by_slide[1][1]
    assert (logo["left"], logo["top"], logo["width"], logo["height"]) == (0.52, 1.5, 2.96, 1.0)
    assert logo["alt"] == "Certification mark — CE mark"
    assert deck_elements.count(DECK, "picture") == 3  # the one inside the group too

    assert lines == [
        "  [box_white] text @ 0.5,0.5 3x1: Dark text in a white box",
        "  [box_default] text @ 4,0.5 3x1: Default-fill shape",
        "  [box_empty] shape (ELLIPSE) @ 7.5,0.5 1x1",
        "  [tb_plain] text @ 0.5,2 3x0.5: A caption in a text box",
        "  [tb_empty] empty text box @ 4,2 3x0.5",
        "  [line_1] line @ 0.5,3 3x0.01",
        # A table's own size is a placeholder; its columns and rows are 4in x 1in.
        "  [tbl_1] table (2x2) @ 4,3 4x1: Part |  /  | M4 screw",
        "  [grp_1] group of 2 @ 0.51,4 3.19x0.5",
        "    [img_grp] picture @ 0.51,4 1.48x0.5",
        "    [tb_grp] text @ 2.2,4 1.5x0.5: Grouped label",
    ]


def test_where_on_the_slide_reads_as_a_person_would_say_it():
    where = deck_elements.where_on_slide
    assert where({"left": 0.5, "top": 0.4, "width": 2, "height": 1}, 10, 5.63) == "top left"
    assert where({"left": 7.5, "top": 4.3, "width": 2, "height": 1}, 10, 5.63) == "bottom right"
    assert where({"left": 4, "top": 2.3, "width": 2, "height": 1}, 10, 5.63) == "centre"
    assert where({"left": 4, "top": 4.4, "width": 2, "height": 1}, 10, 5.63) == "bottom centre"


# ── changing the theme where the deck is ──────────────────────────────────────

def test_the_decks_own_theme_gets_the_house_colours_and_keeps_its_other_accents():
    requests, scheme = retheme.theme_requests(DECK, DEFAULT_THEME)
    old = retheme.Scheme.of_deck(DECK)

    master = requests[0]["updatePageProperties"]
    assert master["objectId"] == "simple-light-2"
    colours = {c["type"]: retheme.to_hex(c["color"]) for c in master["pageProperties"]["colorScheme"]["colors"]}
    assert list(colours) == list(retheme.SCHEME_TYPES)  # Google wants all twelve, in one go
    assert (colours["DARK1"], colours["LIGHT1"], colours["DARK2"], colours["ACCENT1"]) == (
        P.primary, P.background, P.body, P.accent,
    )
    assert colours["ACCENT4"] == old.colours["ACCENT4"] == "FFAB40"
    assert scheme.resolve({"themeColor": "TEXT1"}) == P.primary
    # A layout that shows the master's background is left to it.
    assert [r["updatePageProperties"]["objectId"] for r in requests] == ["simple-light-2"]

    fonts = retheme.master_text_requests(DECK, DEFAULT_THEME)
    ids = [r["updateTextStyle"]["objectId"] for r in fonts]
    # Google refuses a box that holds only its closing line break.
    assert "p1_i0" in ids and "p10_i0" not in ids


def test_slides_are_restyled_and_what_was_chosen_on_purpose_is_kept():
    scheme = retheme.Scheme.of_deck(DECK).themed(DEFAULT_THEME)
    per_slide, counts = retheme.slide_requests(DECK, DEFAULT_THEME, scheme)
    text, pics, mix = per_slide

    # Every slide gets the background, set on the slide itself.
    for requests, slide_id in zip(per_slide, ("s_text", "s_pics", "s_mix")):
        fill = requests[0]["updatePageProperties"]
        assert fill["objectId"] == slide_id
        assert _hex(fill["pageProperties"]["pageBackgroundFill"]["solidFill"]["color"]) == P.background

    # A title is the theme's main text colour, the rest its body colour.
    title = _by_id(text, "s_text_title")[0]["updateTextStyle"]
    assert title["style"]["fontFamily"] == DEFAULT_THEME.fonts.display
    assert _hex(title["style"]["foregroundColor"]["opaqueColor"]) == P.primary
    body = _by_id(text, "s_text_body")
    assert _hex(body[0]["updateTextStyle"]["style"]["foregroundColor"]["opaqueColor"]) == P.body
    # The word the author made red is red again afterwards, and only that word.
    kept = body[1]["updateTextStyle"]
    assert kept["textRange"] == {"type": "FIXED_RANGE", "startIndex": 16, "endIndex": 23}
    assert _hex(kept["style"]["foregroundColor"]["opaqueColor"]) == "D91A1A"
    assert len(body) == 2

    # Pictures are not touched at all.
    assert not _by_id(pics, "img_logo") and not _by_id(pics, "img_photo")

    # A white box would glare: it becomes the theme's card, and its black text readable.
    white = _by_id(mix, "box_white")
    assert _hex(white[0]["updateShapeProperties"]["shapeProperties"]["shapeBackgroundFill"]["solidFill"]["color"]) == P.card
    assert _hex(white[1]["updateTextStyle"]["style"]["foregroundColor"]["opaqueColor"]) == P.body
    assert len(white) == 2  # black on the card is not kept
    # A box filled from the theme changed with the theme: only its text is set.
    assert [next(iter(r)) for r in _by_id(mix, "box_default")] == ["updateTextStyle"]
    # Empty shapes get nothing Google would refuse.
    assert not _by_id(mix, "tb_empty") and not _by_id(mix, "box_empty")
    # A caption that named a theme colour keeps naming it.
    caption = _by_id(mix, "tb_plain")
    assert caption[1]["updateTextStyle"]["style"]["foregroundColor"]["opaqueColor"] == {"themeColor": "DARK2"}
    # Text inside a group and inside table cells is reached.
    assert _by_id(mix, "tb_grp")
    cells = [r["updateTextStyle"]["cellLocation"] for r in _by_id(mix, "tbl_1") if "updateTextStyle" in r]
    assert cells == [{"rowIndex": 0, "columnIndex": 0}, {"rowIndex": 1, "columnIndex": 1}]

    assert (counts.slides, counts.pictures, counts.fills, counts.tables, counts.kept_colours) == (3, 3, 1, 1, 1)


def test_a_line_that_would_vanish_is_made_visible_when_the_theme_could_not_change():
    # With the deck's own theme unchanged, its dark line would sit on a black page.
    old = retheme.Scheme.of_deck(DECK)
    mix = retheme.slide_requests(DECK, DEFAULT_THEME, old)[0][2]
    line = _by_id(mix, "line_1")[0]["updateLineProperties"]
    assert _hex(line["lineProperties"]["lineFill"]["solidFill"]["color"]) == P.body
    # The theme-filled box is then still light grey, so it is changed here instead.
    assert "updateShapeProperties" in _by_id(mix, "box_default")[0]

    themed = old.themed(DEFAULT_THEME)
    assert not _by_id(retheme.slide_requests(DECK, DEFAULT_THEME, themed)[0][2], "line_1")


def test_a_photograph_behind_one_slide_is_kept_with_the_colours_chosen_for_it():
    deck = copy.deepcopy(DECK)
    deck["slides"][0]["pageProperties"] = {
        "pageBackgroundFill": {"stretchedPictureFill": {"contentUrl": "https://pictures.invalid/bg"}}
    }
    scheme = retheme.Scheme.of_deck(deck).themed(DEFAULT_THEME)
    per_slide, counts = retheme.slide_requests(deck, DEFAULT_THEME, scheme)

    assert all("updatePageProperties" not in r for r in per_slide[0])
    assert {r["updateTextStyle"]["fields"] for r in per_slide[0]} == {"fontFamily"}
    assert counts.picture_backgrounds == [1]


def test_requests_are_sent_in_whole_slides():
    per_slide = [[{"n": i}] * size for i, size in enumerate((150, 200, 120, 10))]
    groups = retheme.batches(per_slide, limit=400)
    assert [(first, last, len(r)) for first, last, r in groups] == [(1, 2, 350), (3, 4, 130)]


@pytest.mark.asyncio
async def test_retheme_changes_the_theme_then_every_slide(db_session, test_user, google):
    await drive_edit.grant(db_session, test_user.id, "DECK")

    out = await drive_edit.apply_edit(db_session, test_user.id, "DECK", "retheme")

    kinds = [sorted({next(iter(r)) for r in requests}) for _, requests in google]
    assert kinds[0] == ["updatePageProperties"]            # the deck's own theme
    assert "updateTextStyle" in kinds[1]                    # the slides
    assert kinds[2] == ["updateTextStyle"]                  # fonts for slides added later
    assert "put 3 slides in the house theme" in out
    assert "3 pictures left exactly as and where they were" in out
    assert "Kept 1 run of coloured text" in out


@pytest.mark.asyncio
async def test_retheme_still_restyles_the_slides_when_google_refuses_the_theme(db_session, test_user, google, monkeypatch):
    def batch(fid, requests):
        if any("colorScheme" in r.get("updatePageProperties", {}).get("pageProperties", {}) for r in requests):
            raise RuntimeError("colour scheme is read-only here")
        google.append((fid, requests))
        return []

    monkeypatch.setattr(gs, "slides_batch", batch)
    await drive_edit.grant(db_session, test_user.id, "DECK")

    out = await drive_edit.apply_edit(db_session, test_user.id, "DECK", "retheme")

    assert len(google) == 1
    assert any("updateLineProperties" in r for r in google[0][1])  # decided against the old colours
    assert "built-in theme could not be changed" in out


# ── pictures ──────────────────────────────────────────────────────────────────

def test_pictures_are_copied_at_the_same_size_and_place_by_their_own_address():
    batches, placed, problems = slide_images.copy_requests(DECK, DECK, "s_text", ["s_pics", "img_grp", "tbl_1", "missing"])

    assert [p["source_id"] for p in placed] == ["img_logo", "img_photo", "img_grp"]
    logo = batches[0][0]["createImage"]
    source = DECK["slides"][1]["pageElements"][1]
    assert logo["url"] == "https://pictures.invalid/img_logo"
    assert logo["elementProperties"]["pageObjectId"] == "s_text"
    assert logo["elementProperties"]["size"] == source["size"]
    assert logo["elementProperties"]["transform"]["translateX"] == source["transform"]["translateX"]
    # What it was described as comes with it.
    assert batches[0][1]["updatePageElementAltText"]["title"] == "Certification mark"
    assert (placed[0]["left"], placed[0]["top"], placed[0]["width"]) == (0.52, 1.5, 2.96)
    assert problems == ["tbl_1 is a table, not a picture", 'no picture or slide "missing" in the source deck']
    # It landed on the body text that fills that slide.
    assert slide_images.covered_text(DECK["slides"][0], placed) == ["s_text_body"]


def test_a_box_fits_the_one_picture_inside_it_and_a_smaller_canvas_scales_the_rest():
    _, placed, _ = slide_images.copy_requests(
        DECK, DECK, "s_text", ["img_grp"], {"left": 1, "top": 1, "width": 6, "height": 3}
    )
    # 1.48 x 0.5 keeps its shape: as wide as the box, centred in its height.
    assert (placed[0]["left"], placed[0]["top"], placed[0]["width"], placed[0]["height"]) == (1.0, 1.49, 6.0, 2.03)

    with pytest.raises(SlideEditError, match="A box places one picture"):
        slide_images.copy_requests(DECK, DECK, "s_text", ["s_pics"], {"left": 1, "top": 1, "width": 6, "height": 3})

    half = copy.deepcopy(DECK)
    half["pageSize"] = {"width": {"magnitude": 4572000}, "height": {"magnitude": 2571750}}
    _, placed, _ = slide_images.copy_requests(DECK, half, "s_text", ["img_photo"])
    assert (placed[0]["left"], placed[0]["top"], placed[0]["width"], placed[0]["height"]) == (2.25, 0.83, 2.0, 1.34)


def test_a_cropped_picture_is_reported_because_the_crop_does_not_come_across():
    deck = copy.deepcopy(DECK)
    deck["slides"][1]["pageElements"][2]["image"]["imageProperties"]["cropProperties"] = {"leftOffset": 0.2}

    _, placed, _ = slide_images.copy_requests(deck, DECK, "s_text", ["img_photo"])

    assert placed[0]["cropped"] is True
    assert "cropped" in tools._deck_element_lines(deck_elements.describe_page(deck["slides"][1])[2])[0]


def test_moving_keeps_the_size_and_resizing_keeps_the_corner():
    move, before, after = slide_images.move_request(DECK, "img_photo", {"left": 1, "top": 2})
    assert move["updatePageElementTransform"]["applyMode"] == "RELATIVE"
    assert move["updatePageElementTransform"]["transform"]["translateX"] == round((1 - 4.5) * 914400)
    assert (after["width"], after["height"]) == (before["width"], before["height"])

    resize = slide_images.move_request(DECK, "img_photo", {"left": 1, "top": 2, "width": 2, "height": 1.34})[0]
    tf = resize["updatePageElementTransform"]["transform"]
    assert resize["updatePageElementTransform"]["applyMode"] == "ABSOLUTE"
    assert tf["translateX"] == 914400 and tf["scaleX"] == pytest.approx(266.0073 * 2 / 4.0, rel=1e-3)

    with pytest.raises(SlideEditError, match="inside the group grp_1"):
        slide_images.move_request(DECK, "img_grp", {"left": 1, "top": 1})
    with pytest.raises(SlideEditError, match="moved but not resized"):
        slide_images.move_request(DECK, "grp_1", {"left": 1, "top": 1, "width": 9, "height": 2})


@pytest.mark.asyncio
async def test_copy_image_reads_the_other_deck_and_writes_only_to_this_one(db_session, test_user, google, monkeypatch):
    await drive_edit.grant(db_session, test_user.id, "DECK")

    out = await drive_edit.apply_edit(
        db_session, test_user.id, "DECK", "copy_image",
        cell_range="s_mix", source_file_id="SOURCE", source_ids=["img_logo", "img_photo"],
    )

    assert [fid for fid, _ in google] == ["DECK"]
    assert [r["createImage"]["url"] for r in google[0][1] if "createImage" in r] == [
        "https://pictures.invalid/img_logo", "https://pictures.invalid/img_photo",
    ]
    assert "copied 2 pictures onto slide s_mix" in out and "(from img_logo)" in out

    # One picture Google will not fetch does not cost the others.
    google.clear()

    def batch(fid, requests):
        if len([r for r in requests if "createImage" in r]) > 1 or "img_photo" in requests[0]["createImage"]["url"]:
            raise RuntimeError("could not fetch image")
        google.append((fid, requests))
        return []

    monkeypatch.setattr(gs, "slides_batch", batch)
    out = await drive_edit.apply_edit(
        db_session, test_user.id, "DECK", "copy_image",
        cell_range="s_mix", source_file_id="SOURCE", source_ids=["img_logo", "img_photo"],
    )
    assert len(google) == 1 and "copied 1 picture onto slide s_mix" in out
    assert "Google would not copy img_photo" in out


@pytest.mark.asyncio
async def test_delete_element_removes_a_picture_and_says_what_it_was(db_session, test_user, google):
    await drive_edit.grant(db_session, test_user.id, "DECK")

    out = await drive_edit.apply_edit(db_session, test_user.id, "DECK", "delete_element", cell_range="img_logo")
    assert google == [("DECK", [{"deleteObject": {"objectId": "img_logo"}}])]
    assert "deleted the picture img_logo from slide 2" in out

    # The name the mode had before still works for a conversation that used it.
    out = await drive_edit.apply_edit(db_session, test_user.id, "DECK", "delete_shape", cell_range="tbl_1")
    assert "deleted the table (2x2) tbl_1" in out

    google.clear()
    with pytest.raises(drive_edit.DriveEditError, match="is slide 3, not something on a slide"):
        await drive_edit.apply_edit(db_session, test_user.id, "DECK", "delete_element", cell_range="s_mix")
    with pytest.raises(drive_edit.DriveEditError, match="nothing was deleted"):
        await drive_edit.apply_edit(db_session, test_user.id, "DECK", "delete_element", cell_range="not_here")
    assert google == []


@pytest.mark.asyncio
async def test_the_new_modes_need_the_same_permission_as_any_edit(db_session, test_user, google):
    for mode in ("retheme", "copy_image", "add_image", "move_element", "delete_element"):
        with pytest.raises(drive_edit.DriveEditError, match="No edit permission"):
            await drive_edit.apply_edit(db_session, test_user.id, "DECK", mode, cell_range="img_logo")
    assert google == []


# ── a copy to work on ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_copy_carries_the_edit_permission_the_original_had(db_session, test_user, google, monkeypatch):
    monkeypatch.setattr(gs, "drive_copy_file", lambda fid, name="": {
        "id": f"{fid}-copy", "name": name or "Copy of Housing assembly guide",
        "mime_type": drive_edit.SLIDES_MIME, "url": "https://docs.invalid/copy", "source_name": "Housing assembly guide",
    })

    out = await drive_edit.copy_file(db_session, test_user.id, "DECK")
    assert "New file_id: DECK-copy" in out and "Ask for edit permission on this NEW id" in out
    assert await drive_edit.get_active_grant(db_session, test_user.id, "DECK-copy") is None

    await drive_edit.grant(db_session, test_user.id, "DECK")
    out = await drive_edit.copy_file(db_session, test_user.id, "DECK", "Housing guide (house theme)")
    assert 'New file: "Housing guide (house theme)"' in out and "ready to edit now" in out
    assert await drive_edit.get_active_grant(db_session, test_user.id, "DECK-copy") is not None


# ── looking at a slide ────────────────────────────────────────────────────────

def _png(width: int, height: int, mode: str = "RGB") -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new(mode, (width, height), "white").save(out, format="PNG")
    return out.getvalue()


@pytest.mark.asyncio
async def test_look_at_slide_shows_the_slide_to_the_vision_model_and_names_its_pictures(db_session, test_user, monkeypatch):
    seen: dict = {}

    async def extraction(db, **kw):
        seen.update(kw)
        return SimpleNamespace(
            status="ok", raw_text="[FIGURE] A CE mark, top left. A photograph of a fjord, right.",
            model="claude-test", error=None, structured={"answer": "Yes: a CE mark, top left."},
        )

    async def nothing_stored(db, raw, user_id):
        return None

    async def allowed(*a, **kw):
        return None

    monkeypatch.setattr(gs, "get_credentials", lambda: object())
    monkeypatch.setattr(gs, "slides_get", lambda fid, fields=None: DECK)
    monkeypatch.setattr(gs, "slides_thumbnail", lambda fid, page: _png(1600, 900))
    monkeypatch.setattr(gs, "fetch_bytes", lambda url: (_png(5000, 3000, "RGBA"), "image/png"))
    monkeypatch.setattr("services.document_extraction.extract_document", extraction)
    monkeypatch.setattr("services.document_extraction.find_stored_transcription", nothing_stored)
    monkeypatch.setattr("services.drive_policy.check_drive_target", allowed)
    ctx = SimpleNamespace(db=db_session, user_id=test_user.id, conversation_id=None)
    deck = "https://docs.google.com/presentation/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit"

    out = await tools.execute_look_at_slide(
        ctx, {"file_id": deck, "slide": "2", "question": "Is there a certification mark?"}
    )
    assert seen["instruction"] == "Is there a certification mark?"
    assert seen["source_ref"] == "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789#s_pics"
    assert "Looked at slide 2" in out and "Answer: Yes: a CE mark, top left." in out
    # So what is described can be matched to an id.
    assert "[img_logo] top left — 0.52,1.5 2.96x1in" in out
    assert "[img_photo] middle right" in out

    # One picture alone, and a 5000-pixel render is brought down to a size the model takes.
    out = await tools.execute_look_at_slide(ctx, {"file_id": deck, "element_id": "img_photo"})
    from PIL import Image

    assert max(Image.open(io.BytesIO(seen["raw"])).size) == 1600
    assert seen["instruction"] is None and "Looked at picture img_photo on slide 2" in out

    assert "is a table, not a picture" in await tools.execute_look_at_slide(ctx, {"file_id": deck, "element_id": "tbl_1"})
    assert 'no slide "9"' in await tools.execute_look_at_slide(ctx, {"file_id": deck, "slide": "9"})
