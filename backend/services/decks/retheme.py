"""Put an existing deck into the house theme without rebuilding it.

Rebuilding a deck to change its look throws away everything that is not text:
the pictures, their crops, where each one sits. So the look is changed where
the deck is. Two layers:

1. The deck's own theme (its master): colour scheme, background and fonts.
   Everything that follows the theme changes with it, and so do slides added
   by hand afterwards. Google does not always allow this, so it is best effort.
2. Each slide, explicitly: background, the font and colour of every piece of
   text, and whatever would be unreadable on the new background (a white box,
   a black line). This layer alone is enough for the slides to look right.

What is kept: pictures, positions, sizes, text sizes, and any colour the author
chose that still reads on the new background (a red "WARNING", a blue callout).

Pure functions over the JSON `presentations.get` returns; the caller sends the
requests.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from services.decks import deck_elements as de
from services.decks.theme import DeckTheme

# The twelve colours a master's scheme must name, all of them, to be updated.
SCHEME_TYPES = (
    "DARK1", "LIGHT1", "DARK2", "LIGHT2",
    "ACCENT1", "ACCENT2", "ACCENT3", "ACCENT4", "ACCENT5", "ACCENT6",
    "HYPERLINK", "FOLLOWED_HYPERLINK",
)
_ALIASES = {"TEXT1": "DARK1", "BACKGROUND1": "LIGHT1", "TEXT2": "DARK2", "BACKGROUND2": "LIGHT2"}
_TITLES = ("TITLE", "CENTERED_TITLE")

# Below these, one colour on another is hard or impossible to read.
_READABLE = 4.5       # ordinary text
_READABLE_COLOUR = 3  # coloured text and lines
_VISIBLE = 1.6        # an outline or a border


def to_hex(rgb: dict | None) -> str:
    """Google leaves out a component that is zero: `{}` is black."""
    rgb = rgb or {}
    return "".join(f"{round(float(rgb.get(k) or 0.0) * 255):02X}" for k in ("red", "green", "blue"))


def to_rgb(hex_colour: str) -> dict:
    h = hex_colour.lstrip("#")
    return {"red": int(h[0:2], 16) / 255, "green": int(h[2:4], 16) / 255, "blue": int(h[4:6], 16) / 255}


def _luminance(hex_colour: str) -> float:
    def channel(v: int) -> float:
        c = v / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    h = hex_colour.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def is_coloured(hex_colour: str) -> bool:
    """A hue someone chose, as opposed to black, white or a grey."""
    h = hex_colour.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return max(r, g, b) - min(r, g, b) > 60


@dataclass(frozen=True)
class Scheme:
    """A master's theme colours, by name."""

    colours: dict[str, str]

    @classmethod
    def of_deck(cls, deck: dict) -> "Scheme":
        for master in deck.get("masters") or []:
            listed = ((master.get("pageProperties") or {}).get("colorScheme") or {}).get("colors") or []
            if listed:
                return cls({c.get("type", ""): to_hex(c.get("color")) for c in listed})
        return cls({})

    def themed(self, theme: DeckTheme) -> "Scheme":
        """This scheme with the house colours in the places that carry a deck's look.

        The names are Google's, from a light theme: DARK1 is the main text and
        LIGHT1 the page. The other accents are left as they are, because a
        diagram that tells six things apart by colour needs six colours.
        """
        p = theme.palette
        wanted = {"DARK1": p.primary, "LIGHT1": p.background, "DARK2": p.body, "LIGHT2": p.panel, "ACCENT1": p.accent}
        out = {t: self.colours.get(t) or (p.accent if t.startswith("ACCENT") else p.body) for t in SCHEME_TYPES}
        out.update(wanted)
        return Scheme(out)

    def resolve(self, colour: dict | None) -> str | None:
        """A fill's or a run's colour as hex, or None when it names nothing we know."""
        if not colour:
            return None
        if "rgbColor" in colour:
            return to_hex(colour["rgbColor"])
        name = colour.get("themeColor")
        return self.colours.get(_ALIASES.get(name, name)) if name else None

    def as_request(self) -> list[dict]:
        return [{"type": t, "color": to_rgb(self.colours[t])} for t in SCHEME_TYPES]


@dataclass
class Counts:
    slides: int = 0
    text: int = 0
    fills: int = 0
    lines: int = 0
    tables: int = 0
    kept_colours: int = 0
    pictures: int = 0
    picture_backgrounds: list[int] = field(default_factory=list)
    word_art: int = 0


def _solid(hex_colour: str) -> dict:
    return {"solidFill": {"color": {"rgbColor": to_rgb(hex_colour)}}}


def _rendered(fill: dict | None) -> dict | None:
    """The colour of a fill that is actually drawn, else None."""
    fill = fill or {}
    if fill.get("propertyState") in ("NOT_RENDERED", "INHERIT"):
        return None
    return (fill.get("solidFill") or {}).get("color")


def _own_picture_background(page: dict) -> bool:
    fill = (page.get("pageProperties") or {}).get("pageBackgroundFill") or {}
    return fill.get("propertyState") != "INHERIT" and "stretchedPictureFill" in fill


def theme_requests(deck: dict, theme: DeckTheme) -> tuple[list[dict], Scheme]:
    """Change the deck's own theme: every master's colours and background.

    Returns the requests and the scheme they install.
    """
    scheme = Scheme.of_deck(deck).themed(theme)
    background = _solid(theme.palette.background)
    requests: list[dict] = []
    for master in deck.get("masters") or []:
        requests.append({"updatePageProperties": {
            "objectId": master["objectId"],
            "pageProperties": {"colorScheme": {"colors": scheme.as_request()}, "pageBackgroundFill": background},
            "fields": "colorScheme.colors,pageBackgroundFill.solidFill.color",
        }})
    for layout in deck.get("layouts") or []:
        fill = (layout.get("pageProperties") or {}).get("pageBackgroundFill") or {}
        if fill.get("propertyState") == "INHERIT":
            continue  # it shows the master's, which was just set
        requests.append({"updatePageProperties": {
            "objectId": layout["objectId"],
            "pageProperties": {"pageBackgroundFill": background},
            "fields": "pageBackgroundFill.solidFill.color",
        }})
    return requests, scheme


def _has_text(text: dict | None) -> bool:
    """Google counts a box holding only its closing line break as having no text."""
    return sum(
        len((i.get("textRun") or i.get("autoText") or {}).get("content") or "")
        for i in (text or {}).get("textElements") or []
    ) > 1


def master_text_requests(deck: dict, theme: DeckTheme) -> list[dict]:
    """The theme's font on the placeholders new slides are made from."""
    requests: list[dict] = []
    for page in (deck.get("masters") or []) + (deck.get("layouts") or []):
        for el, _, _ in de.walk(page.get("pageElements") or []):
            shape = el.get("shape") or {}
            if not shape.get("placeholder") or not _has_text(shape.get("text")):
                continue
            requests.append({"updateTextStyle": {
                "objectId": el["objectId"],
                "textRange": {"type": "ALL"},
                "style": {"fontFamily": theme.fonts.display},
                "fields": "fontFamily",
            }})
    return requests


def _text_requests(
    object_id: str,
    text: dict | None,
    *,
    title: bool,
    backdrop: str,
    theme: DeckTheme,
    scheme: Scheme,
    recolour: bool,
    counts: Counts,
    cell: dict | None = None,
) -> list[dict]:
    """The theme's font on all of one text, and a colour that reads on what is behind it.

    A colour the author set that still reads there is put back afterwards.
    """
    items = (text or {}).get("textElements") or []
    runs = [
        (int(i.get("startIndex") or 0), int(i.get("endIndex") or 0), i.get("textRun") or i.get("autoText") or {})
        for i in items if "textRun" in i or "autoText" in i
    ]
    if not any((run.get("content") or "").strip() for _, _, run in runs):
        return []

    p = theme.palette
    target = {"objectId": object_id, **({"cellLocation": cell} if cell else {})}
    style: dict = {"fontFamily": theme.fonts.display}
    fields = ["fontFamily"]
    if recolour:
        wanted = p.primary if title else p.body
        if contrast(wanted, backdrop) < _READABLE_COLOUR:
            wanted = max((p.primary, p.background, p.body), key=lambda c: contrast(c, backdrop))
        style["foregroundColor"] = {"opaqueColor": {"rgbColor": to_rgb(wanted)}}
        fields.append("foregroundColor")
    requests = [{"updateTextStyle": {
        **target, "textRange": {"type": "ALL"}, "style": style, "fields": ",".join(fields),
    }}]
    counts.text += 1
    if not recolour:
        return requests

    last = max(end for _, end, _ in runs)
    for start, end, run in runs:
        own = ((run.get("style") or {}).get("foregroundColor") or {}).get("opaqueColor")
        seen = scheme.resolve(own)
        if seen is None or not (run.get("content") or "").strip():
            continue
        if contrast(seen, backdrop) < (_READABLE_COLOUR if is_coloured(seen) else _READABLE):
            continue
        if end == last and (run.get("content") or "").endswith("\n"):
            end -= 1  # the closing line break belongs to the box, not the run
        if end <= start:
            continue
        requests.append({"updateTextStyle": {
            **target,
            "textRange": {"type": "FIXED_RANGE", "startIndex": start, "endIndex": end},
            "style": {"foregroundColor": {"opaqueColor": own}},
            "fields": "foregroundColor",
        }})
        if is_coloured(seen):
            counts.kept_colours += 1
    return requests


def _fill_backdrop(fill: dict | None, theme: DeckTheme, scheme: Scheme) -> tuple[str, bool]:
    """What will be behind a filled box's text, and whether the fill has to change.

    A white or grey box on a dark page glares; it becomes the theme's card. A
    box in a colour somebody chose keeps it.
    """
    p = theme.palette
    seen = scheme.resolve(_rendered(fill))
    if seen is None:
        return p.background, False
    if not is_coloured(seen) and contrast(seen, p.background) >= _READABLE_COLOUR:
        return p.card, True
    return seen, False


def _shape_requests(el: dict, theme: DeckTheme, scheme: Scheme, recolour: bool, counts: Counts) -> list[dict]:
    shape = el["shape"]
    p = theme.palette
    props = shape.get("shapeProperties") or {}
    requests: list[dict] = []
    backdrop = p.background
    if recolour:
        backdrop, change = _fill_backdrop(props.get("shapeBackgroundFill"), theme, scheme)
        new_props: dict = {}
        fields: list[str] = []
        if change:
            new_props["shapeBackgroundFill"] = _solid(p.card)
            fields.append("shapeBackgroundFill.solidFill.color")
            counts.fills += 1
        outline = props.get("outline") or {}
        edge = scheme.resolve(_rendered({**outline, "solidFill": (outline.get("outlineFill") or {}).get("solidFill")}))
        if edge is not None and contrast(edge, p.background) < _VISIBLE:
            new_props["outline"] = {"outlineFill": _solid(p.dim)}
            fields.append("outline.outlineFill.solidFill.color")
        if fields:
            requests.append({"updateShapeProperties": {
                "objectId": el["objectId"], "shapeProperties": new_props, "fields": ",".join(fields),
            }})
    requests += _text_requests(
        el["objectId"], shape.get("text"),
        title=(shape.get("placeholder") or {}).get("type") in _TITLES,
        backdrop=backdrop, theme=theme, scheme=scheme, recolour=recolour, counts=counts,
    )
    return requests


def _line_requests(el: dict, theme: DeckTheme, scheme: Scheme, counts: Counts) -> list[dict]:
    fill = ((el["line"].get("lineProperties") or {}).get("lineFill")) or {}
    seen = scheme.resolve(_rendered(fill))
    if seen is None or contrast(seen, theme.palette.background) >= _READABLE_COLOUR:
        return []
    counts.lines += 1
    return [{"updateLineProperties": {
        "objectId": el["objectId"],
        "lineProperties": {"lineFill": _solid(theme.palette.body)},
        "fields": "lineFill.solidFill.color",
    }}]


def _table_requests(el: dict, theme: DeckTheme, scheme: Scheme, recolour: bool, counts: Counts) -> list[dict]:
    table = el["table"]
    p = theme.palette
    requests: list[dict] = []
    for r, row in enumerate(table.get("tableRows") or []):
        for c, cell in enumerate(row.get("tableCells") or []):
            where = {"rowIndex": r, "columnIndex": c}
            backdrop = p.background
            if recolour:
                fill = (cell.get("tableCellProperties") or {}).get("tableCellBackgroundFill")
                backdrop, change = _fill_backdrop(fill, theme, scheme)
                if change:
                    requests.append({"updateTableCellProperties": {
                        "objectId": el["objectId"],
                        "tableRange": {"location": where, "rowSpan": 1, "columnSpan": 1},
                        "tableCellProperties": {"tableCellBackgroundFill": _solid(p.card)},
                        "fields": "tableCellBackgroundFill.solidFill.color",
                    }})
            requests += _text_requests(
                el["objectId"], cell.get("text"), title=False, backdrop=backdrop,
                theme=theme, scheme=scheme, recolour=recolour, counts=counts, cell=where,
            )
    if recolour:
        borders = [
            (cell.get("tableBorderProperties") or {}).get("tableBorderFill")
            for rows in (table.get("horizontalBorderRows") or [], table.get("verticalBorderRows") or [])
            for row in rows for cell in row.get("tableBorderCells") or []
        ]
        seen = [s for s in (scheme.resolve(_rendered(b)) for b in borders) if s is not None]
        if any(contrast(s, p.background) < _VISIBLE for s in seen):
            requests.append({"updateTableBorderProperties": {
                "objectId": el["objectId"],
                "borderPosition": "ALL",
                "tableBorderProperties": {"tableBorderFill": _solid(p.dim)},
                "fields": "tableBorderFill.solidFill.color",
            }})
    counts.tables += 1
    return requests


def slide_requests(deck: dict, theme: DeckTheme, scheme: Scheme) -> tuple[list[list[dict]], Counts]:
    """One list of requests per slide, in deck order, and what they amount to.

    `scheme` is the deck's theme colours as they are when these run: the new
    ones when the theme was changed first, the old ones when it could not be.
    """
    counts = Counts()
    per_slide: list[list[dict]] = []
    for number, page in enumerate(deck.get("slides") or [], start=1):
        requests: list[dict] = []
        # A photograph somebody put behind this one slide stays, and so do the
        # colours chosen to read on it. Only the font changes there.
        recolour = not _own_picture_background(page)
        if recolour:
            requests.append({"updatePageProperties": {
                "objectId": page["objectId"],
                "pageProperties": {"pageBackgroundFill": _solid(theme.palette.background)},
                "fields": "pageBackgroundFill.solidFill.color",
            }})
        else:
            counts.picture_backgrounds.append(number)
        for el, _, _ in de.walk(page.get("pageElements") or []):
            if "shape" in el:
                requests += _shape_requests(el, theme, scheme, recolour, counts)
            elif "line" in el and recolour:
                requests += _line_requests(el, theme, scheme, counts)
            elif "table" in el:
                requests += _table_requests(el, theme, scheme, recolour, counts)
            elif "image" in el:
                counts.pictures += 1
            elif "wordArt" in el:
                counts.word_art += 1
        counts.slides += 1
        per_slide.append(requests)
    return per_slide, counts


def batches(per_slide: list[list[dict]], limit: int = 400) -> list[tuple[int, int, list[dict]]]:
    """Whole slides grouped into requests of a sendable size: (first slide, last slide, requests)."""
    out: list[tuple[int, int, list[dict]]] = []
    first, current = 1, []
    for number, requests in enumerate(per_slide, start=1):
        if current and len(current) + len(requests) > limit:
            out.append((first, number - 1, current))
            first, current = number, []
        current = current + requests
    if current:
        out.append((first, len(per_slide), current))
    return out
