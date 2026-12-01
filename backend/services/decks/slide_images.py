"""Pictures on slides: copying one from another deck, adding one, moving anything.

The Slides API has no "copy this picture to that deck". What it has is that
every picture in a deck carries a short-lived address of its own bytes, and
`createImage` takes an address. Reading the one and giving it to the other
copies the picture, at its original size and place, without the bytes ever
leaving Google.

What does not survive the copy is a crop: Google reports it but will not let it
be set, so a cropped picture arrives whole inside the same frame. The caller is
told which ones.

Pure functions that build requests; the caller reads the decks and sends them.
"""

from __future__ import annotations

import uuid

from services.decks import deck_elements as de
from services.decks.slide_edit import SlideEditError, _overlaps

EMU = de.EMU_PER_INCH
MAX_PICTURES = 40


def _canvas(deck: dict) -> tuple[float, float]:
    page = deck.get("pageSize") or {}
    return (
        float((page.get("width") or {}).get("magnitude") or 0.0),
        float((page.get("height") or {}).get("magnitude") or 0.0),
    )


def _slide(deck: dict, slide_id: str) -> dict | None:
    return next((p for p in deck.get("slides") or [] if p.get("objectId") == slide_id), None)


def _slide_ids(deck: dict, limit: int = 12) -> str:
    return ", ".join(p.get("objectId", "") for p in (deck.get("slides") or [])[:limit])


def _box(raw: dict | None, need: tuple[str, ...]) -> dict | None:
    if not raw:
        return None
    try:
        box = {k: float(raw[k]) for k in ("left", "top", "width", "height") if raw.get(k) is not None}
    except (TypeError, ValueError) as exc:
        raise SlideEditError("box must give its numbers in inches.") from exc
    missing = [k for k in need if k not in box]
    if missing:
        raise SlideEditError(f"box needs {', '.join(missing)} as well, in inches.")
    if any(box.get(k, 1) <= 0 for k in ("width", "height")):
        raise SlideEditError("width and height must be greater than zero.")
    return box


def _fit(el: dict, tf: de.Affine, box: dict) -> de.Affine:
    """The element's transform scaled to sit inside `box`, centred, shape unchanged."""
    left, top, width, height = de.bounds(el, tf)  # type: ignore[misc]
    factor = min(box["width"] * EMU / width, box["height"] * EMU / height)
    scaled = (tf[0] * factor, tf[1] * factor, 0.0, tf[3] * factor, tf[4] * factor, 0.0)
    x0, y0, w, h = de.bounds(el, scaled)  # type: ignore[misc]
    return (
        scaled[0], scaled[1], box["left"] * EMU - x0 + (box["width"] * EMU - w) / 2,
        scaled[3], scaled[4], box["top"] * EMU - y0 + (box["height"] * EMU - h) / 2,
    )


def _onto(tf: de.Affine, source: tuple[float, float], target: tuple[float, float]) -> de.Affine:
    """A place on one canvas as the same place on another of a different size."""
    sw, sh = source
    tw, th = target
    if not sw or not sh or (abs(sw - tw) < 1 and abs(sh - th) < 1):
        return tf
    u = min(tw / sw, th / sh)
    dx, dy = (tw - sw * u) / 2, (th - sh * u) / 2
    return (tf[0] * u, tf[1] * u, tf[2] * u + dx, tf[3] * u, tf[4] * u, tf[5] * u + dy)


def _wanted(source: dict, ids: list[str]) -> tuple[list[tuple[dict, de.Affine]], list[str]]:
    """The pictures the ids name. A slide id means every picture on that slide,
    a group id every picture in the group."""
    found: list[tuple[dict, de.Affine]] = []
    problems: list[str] = []
    for raw in ids:
        object_id = str(raw).strip()
        if not object_id:
            continue
        page = _slide(source, object_id)
        if page is not None:
            on_page = de.pictures(page)
            if not on_page:
                problems.append(f"slide {object_id} has no pictures")
            found += on_page
            continue
        hit = de.find(source, object_id)
        if hit is None:
            problems.append(f'no picture or slide "{object_id}" in the source deck')
            continue
        _, el, tf, _ = hit
        if "image" in el:
            found.append((el, tf))
        elif "elementGroup" in el:
            inside = [(c, t) for c, t, _ in de.walk(el["elementGroup"].get("children") or [], tf) if "image" in c]
            if not inside:
                problems.append(f"group {object_id} has no pictures in it")
            found += inside
        else:
            problems.append(f"{object_id} is a {de.kind_of(el)}, not a picture")
    seen: set[str] = set()
    unique = [(el, tf) for el, tf in found if not (el["objectId"] in seen or seen.add(el["objectId"]))]
    return unique, problems


def copy_requests(
    source: dict,
    target: dict,
    slide_id: str,
    ids: list[str],
    box: dict | None = None,
) -> tuple[list[list[dict]], list[dict], list[str]]:
    """Requests that put the named pictures of `source` on one slide of `target`.

    Returns (one request list per picture, what each one is, what could not be
    done). Each picture keeps its size and place unless `box` says where the
    one picture goes.
    """
    page = _slide(target, slide_id)
    if page is None:
        raise SlideEditError(f'No slide "{slide_id}" in this deck. Slide ids are: {_slide_ids(target)}.')
    wanted, problems = _wanted(source, ids)
    if not wanted:
        raise SlideEditError(
            "Nothing to copy: " + ("; ".join(problems) or "name the pictures by id, or a slide id for all of its pictures")
            + ". read_deck on the source deck lists every picture with its id."
        )
    if len(wanted) > MAX_PICTURES:
        raise SlideEditError(f"That is {len(wanted)} pictures; copy at most {MAX_PICTURES} at a time.")
    place = _box(box, ("left", "top", "width", "height"))
    if place and len(wanted) > 1:
        raise SlideEditError(
            "A box places one picture. Copy several without a box (each keeps its place) "
            "or one at a time with a box each."
        )

    batches: list[list[dict]] = []
    placed: list[dict] = []
    for el, tf in wanted:
        image = el["image"]
        url = image.get("contentUrl")
        if not url:
            problems.append(f"{el['objectId']} has no picture data Google will hand out")
            continue
        where = _fit(el, tf, place) if place else _onto(tf, _canvas(source), _canvas(target))
        new_id = f"lgi{uuid.uuid4().hex[:13]}"
        requests: list[dict] = [{"createImage": {
            "objectId": new_id,
            "url": url,
            "elementProperties": {"pageObjectId": slide_id, "size": el["size"], "transform": de.as_transform(where)},
        }}]
        title, description = str(el.get("title") or ""), str(el.get("description") or "")
        if title or description:
            requests.append({"updatePageElementAltText": {"objectId": new_id, "title": title, "description": description}})
        batches.append(requests)
        placed.append({
            "object_id": new_id,
            "source_id": el["objectId"],
            "cropped": de.is_cropped(el),
            **(de.box_of(el, where) or {}),
        })
    return batches, placed, problems


def covered_text(page: dict, placed: list[dict]) -> list[str]:
    """Ids of text on the slide that a newly placed picture now sits over."""
    hits: set[str] = set()
    for el, tf, _ in de.walk(page.get("pageElements") or []):
        if "shape" not in el or not de.text_of(el["shape"].get("text")):
            continue
        box = de.box_of(el, tf)
        if box and any("left" in p and _overlaps(p, box) for p in placed):
            hits.add(el.get("objectId", ""))
    return sorted(hits)


def add_request(target: dict, slide_id: str, url: str, box: dict | None) -> tuple[list[dict], str]:
    """A picture from a public web address, fitted inside `box`."""
    if _slide(target, slide_id) is None:
        raise SlideEditError(f'No slide "{slide_id}" in this deck. Slide ids are: {_slide_ids(target)}.')
    url = url.strip()
    if not url.lower().startswith(("https://", "http://")) or len(url) > 2000:
        raise SlideEditError(
            "add_image needs the picture's web address in text: an https link Google can open "
            "without signing in. A picture that is in another deck is copied with copy_image instead."
        )
    place = _box(box, ("left", "top", "width", "height"))
    if place is None:
        raise SlideEditError("add_image needs a box: left, top, width and height in inches.")
    width, height = _canvas(target)
    if (place["left"] < 0 or place["top"] < 0
            or (place["left"] + place["width"]) * EMU > width + 9144
            or (place["top"] + place["height"]) * EMU > height + 9144):
        raise SlideEditError(
            f"That box runs off the slide, which is {width / EMU:.2f}in x {height / EMU:.2f}in."
        )
    new_id = f"lgi{uuid.uuid4().hex[:13]}"
    return [{"createImage": {
        "objectId": new_id,
        "url": url,
        "elementProperties": {
            "pageObjectId": slide_id,
            "size": {
                "width": {"magnitude": round(place["width"] * EMU), "unit": "EMU"},
                "height": {"magnitude": round(place["height"] * EMU), "unit": "EMU"},
            },
            "transform": {
                "scaleX": 1, "scaleY": 1,
                "translateX": round(place["left"] * EMU), "translateY": round(place["top"] * EMU),
                "unit": "EMU",
            },
        },
    }}], new_id


def move_request(deck: dict, object_id: str, box: dict | None) -> tuple[dict, dict, dict]:
    """Move an element, and resize it when the box gives a new size.

    Returns (request, where it was, where it will be), boxes in inches.
    """
    if _slide(deck, object_id) is not None:
        raise SlideEditError(f"{object_id} is a slide. move_element moves one thing on a slide.")
    hit = de.find(deck, object_id)
    if hit is None:
        raise SlideEditError(
            f'Nothing with the id "{object_id}" in this deck. read_deck lists every element with its id.'
        )
    _, el, tf, group = hit
    if group is not None:
        raise SlideEditError(
            f"{object_id} is inside the group {group.get('objectId', '')}, and is placed relative to it. "
            "Move the group instead."
        )
    want = _box(box, ())
    if not want:
        raise SlideEditError("move_element needs a box: the new left and top in inches, and width and height to resize.")
    before = de.box_of(el, tf)
    if before is None:
        raise SlideEditError(f"{object_id} has no position Google reports, so it cannot be moved.")
    after = {**before, **want}
    resize = abs(after["width"] - before["width"]) > 0.005 or abs(after["height"] - before["height"]) > 0.005
    if not resize:
        return {"updatePageElementTransform": {
            "objectId": object_id,
            "applyMode": "RELATIVE",
            "transform": {
                "scaleX": 1, "scaleY": 1,
                "translateX": round((after["left"] - before["left"]) * EMU),
                "translateY": round((after["top"] - before["top"]) * EMU),
                "unit": "EMU",
            },
        }}, before, after
    if "elementGroup" in el or de.is_rotated(tf):
        what = "a group" if "elementGroup" in el else "rotated"
        raise SlideEditError(
            f"{object_id} is {what}, so it can be moved but not resized here. "
            "Give only left and top."
        )
    left, top, width, height = de.bounds(el, tf)  # type: ignore[misc]
    sx = tf[0] * (after["width"] * EMU / width)
    sy = tf[4] * (after["height"] * EMU / height)
    x0, y0, _, _ = de.bounds(el, (sx, 0.0, 0.0, 0.0, sy, 0.0))  # type: ignore[misc]
    return {"updatePageElementTransform": {
        "objectId": object_id,
        "applyMode": "ABSOLUTE",
        "transform": {
            "scaleX": sx, "scaleY": sy, "shearX": 0, "shearY": 0,
            "translateX": after["left"] * EMU - x0, "translateY": after["top"] * EMU - y0,
            "unit": "EMU",
        },
    }}, before, after
