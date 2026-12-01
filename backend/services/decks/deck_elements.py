"""Everything on a slide, not only its text.

A deck read as "the text boxes" is blind to most of what is on it: an
assembly guide is pictures with a caption under each. These helpers turn the
Slides API's page elements into plain descriptions (what each one is, where it
sits, its id) so the agent can reason about pictures, shapes, tables, lines and
groups it cannot see, and act on them by id.

Pure functions over the JSON `presentations.get` returns: no Google calls here.
"""

from __future__ import annotations

from typing import Any, Iterator

EMU_PER_INCH = 914400

# [scaleX, shearX, translateX, shearY, scaleY, translateY]
Affine = tuple[float, float, float, float, float, float]
IDENTITY: Affine = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)

_KIND_KEYS = (
    ("image", "picture"),
    ("table", "table"),
    ("line", "line"),
    ("elementGroup", "group"),
    ("video", "video"),
    ("sheetsChart", "chart"),
    ("wordArt", "word art"),
    ("speakerSpotlight", "speaker spotlight"),
)


def affine_of(el: dict) -> Affine:
    tf = el.get("transform") or {}
    return (
        float(tf.get("scaleX") or 0.0), float(tf.get("shearX") or 0.0), float(tf.get("translateX") or 0.0),
        float(tf.get("shearY") or 0.0), float(tf.get("scaleY") or 0.0), float(tf.get("translateY") or 0.0),
    )


def compose(parent: Affine, child: Affine) -> Affine:
    """The child's transform as seen from the page (a group's children are placed relative to it)."""
    pa, pb, ptx, pc, pd, pty = parent
    ca, cb, ctx, cc, cd, cty = child
    return (
        pa * ca + pb * cc, pa * cb + pb * cd, pa * ctx + pb * cty + ptx,
        pc * ca + pd * cc, pc * cb + pd * cd, pc * ctx + pd * cty + pty,
    )


def as_transform(tf: Affine) -> dict:
    return {
        "scaleX": tf[0], "shearX": tf[1], "translateX": tf[2],
        "shearY": tf[3], "scaleY": tf[4], "translateY": tf[5],
        "unit": "EMU",
    }


def is_rotated(tf: Affine) -> bool:
    return abs(tf[1]) > 1e-6 or abs(tf[3]) > 1e-6


def _size(el: dict) -> tuple[float, float]:
    table = el.get("table")
    if table:
        # A table's stated size is a placeholder; its columns and rows are the truth.
        return (
            sum(float((c.get("columnWidth") or {}).get("magnitude") or 0.0) for c in table.get("tableColumns") or []),
            sum(float((r.get("rowHeight") or {}).get("magnitude") or 0.0) for r in table.get("tableRows") or []),
        )
    size = el.get("size") or {}
    return (
        float((size.get("width") or {}).get("magnitude") or 0.0),
        float((size.get("height") or {}).get("magnitude") or 0.0),
    )


def bounds(el: dict, tf: Affine) -> tuple[float, float, float, float] | None:
    """(left, top, width, height) in EMU of the box that encloses a sized element."""
    w, h = _size(el)
    if not w and not h:
        return None
    a, b, tx, c, d, ty = tf
    xs = [a * x + b * y + tx for x, y in ((0, 0), (w, 0), (0, h), (w, h))]
    ys = [c * x + d * y + ty for x, y in ((0, 0), (w, 0), (0, h), (w, h))]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def box_of(el: dict, tf: Affine) -> dict | None:
    """Where an element sits on the page, in inches: the box that encloses it.

    A group has no size of its own; its box is the one around its children.
    """
    if "elementGroup" in el:
        boxes = [
            b for child in (el["elementGroup"].get("children") or [])
            if (b := box_of(child, compose(tf, affine_of(child)))) is not None
        ]
        if not boxes:
            return None
        left = min(b["left"] for b in boxes)
        top = min(b["top"] for b in boxes)
        right = max(b["left"] + b["width"] for b in boxes)
        bottom = max(b["top"] + b["height"] for b in boxes)
        return {"left": round(left, 2), "top": round(top, 2),
                "width": round(right - left, 2), "height": round(bottom - top, 2)}
    found = bounds(el, tf)
    if found is None:
        return None
    return {
        "left": round(found[0] / EMU_PER_INCH, 2),
        "top": round(found[1] / EMU_PER_INCH, 2),
        "width": round(found[2] / EMU_PER_INCH, 2),
        "height": round(found[3] / EMU_PER_INCH, 2),
    }


def text_of(text: dict | None) -> str:
    """The words in a shape or table cell, automatic text (slide numbers) included."""
    parts: list[str] = []
    for item in (text or {}).get("textElements") or []:
        content = (item.get("textRun") or {}).get("content") or (item.get("autoText") or {}).get("content")
        if content:
            parts.append(content)
    return "".join(parts).strip()


def kind_of(el: dict) -> str:
    for key, name in _KIND_KEYS:
        if key in el:
            return name
    if "shape" in el:
        return "text" if text_of(el["shape"].get("text")) else "shape"
    return "element"


def is_cropped(el: dict) -> bool:
    crop = ((el.get("image") or {}).get("imageProperties") or {}).get("cropProperties") or {}
    return any(abs(float(crop.get(k) or 0.0)) > 1e-4 for k in ("leftOffset", "rightOffset", "topOffset", "bottomOffset"))


def _table_text(table: dict) -> str:
    rows = []
    for row in table.get("tableRows") or []:
        rows.append(" | ".join(text_of(cell.get("text")) for cell in row.get("tableCells") or []))
    return " / ".join(r for r in rows if r.strip(" |"))


def describe(el: dict, parent: Affine = IDENTITY) -> dict:
    """One element as the agent is shown it."""
    tf = compose(parent, affine_of(el))
    kind = kind_of(el)
    out: dict[str, Any] = {"object_id": el.get("objectId", ""), "kind": kind, "text": ""}
    box = box_of(el, tf)
    if box:
        out.update(box)
    alt = " — ".join(p for p in (str(el.get("title") or "").strip(), str(el.get("description") or "").strip()) if p)
    if alt:
        out["alt"] = alt
    if is_rotated(tf):
        out["rotated"] = True

    if "shape" in el:
        shape = el["shape"]
        out["text"] = text_of(shape.get("text"))
        out["shape_type"] = shape.get("shapeType", "")
        placeholder = (shape.get("placeholder") or {}).get("type")
        if placeholder:
            out["placeholder"] = placeholder
    elif "image" in el:
        if is_cropped(el):
            out["cropped"] = True
    elif "table" in el:
        table = el["table"]
        out["rows"], out["columns"] = table.get("rows", 0), table.get("columns", 0)
        out["text"] = _table_text(table)
    elif "wordArt" in el:
        out["text"] = str(el["wordArt"].get("renderedText") or "").strip()
    elif "elementGroup" in el:
        out["children"] = [describe(child, tf) for child in el["elementGroup"].get("children") or []]
    return out


def describe_page(page: dict) -> list[dict]:
    return [describe(el) for el in page.get("pageElements") or []]


def walk(elements: list[dict], parent: Affine = IDENTITY, group: dict | None = None) -> Iterator[tuple[dict, Affine, dict | None]]:
    """Every element, groups' children included, with its page transform and the group it is in."""
    for el in elements or []:
        tf = compose(parent, affine_of(el))
        yield el, tf, group
        if "elementGroup" in el:
            yield from walk(el["elementGroup"].get("children") or [], tf, el)


def find(deck: dict, object_id: str) -> tuple[dict, dict, Affine, dict | None] | None:
    """(slide, element, page transform, enclosing group) for an element id, or None."""
    for page in deck.get("slides") or []:
        for el, tf, group in walk(page.get("pageElements") or []):
            if el.get("objectId") == object_id:
                return page, el, tf, group
    return None


def pictures(page: dict) -> list[tuple[dict, Affine]]:
    return [(el, tf) for el, tf, _ in walk(page.get("pageElements") or []) if "image" in el]


def count(deck: dict, kind: str) -> int:
    return sum(
        1 for page in deck.get("slides") or []
        for el, _, _ in walk(page.get("pageElements") or []) if kind_of(el) == kind
    )


def where_on_slide(box: dict, canvas_w: float, canvas_h: float) -> str:
    """'top left', 'centre', 'bottom right': how a person would say where it is."""
    if not canvas_w or not canvas_h:
        return ""
    cx = (box["left"] + box["width"] / 2) / canvas_w
    cy = (box["top"] + box["height"] / 2) / canvas_h
    across = "left" if cx < 0.38 else "right" if cx > 0.62 else ""
    down = "top" if cy < 0.38 else "bottom" if cy > 0.62 else ""
    if not across and not down:
        return "centre"
    return " ".join(p for p in (down or "middle", across or "centre") if p)


def label(item: dict) -> str:
    """'picture', 'table (2x3)', 'shape (ELLIPSE)', 'group of 3', 'title text'."""
    kind = item["kind"]
    if kind == "table":
        return f"table ({item.get('rows', 0)}x{item.get('columns', 0)})"
    if kind == "group":
        return f"group of {len(item.get('children') or [])}"
    if kind == "shape":
        if item.get("shape_type") == "TEXT_BOX":
            return "empty text box"
        return f"shape ({item.get('shape_type') or 'no text'})"
    if kind == "text" and item.get("placeholder") in ("TITLE", "CENTERED_TITLE"):
        return "title"
    return kind
