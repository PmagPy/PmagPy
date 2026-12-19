"""
Forms generated from :class:`pmagpy_app_magic_tools.convert_registry.Field` descriptions.

A converter says what it needs as Fields; this module turns them into widgets
and reads the widgets back into the plain dict :func:`convert_registry.convert_files`
takes. Nothing about a particular converter lives here — a new format in the
registry gets its form for free.

The widget for each kind:

- ``text``: a text input; ``int``/``float`` with a default: numeric inputs;
  a ``float`` with no default (latitude to fill in later): a text input left blank.
- ``bool``: a checkbox.  ``choice``: a select showing the labels.
- ``codes``: a multi-choice; the value is the list of codes chosen.
- a field with ``when`` is shown only while the field it depends on has one of the
  values named (:meth:`Form.applies`).
- ``naming``: a select of the sample-naming conventions and, for the two that
  need a character count, a number beside it; the value is ``'1'``, ``'4-2'`` …
  (or a value of the field's own ``choices``, offered first).

A ``choice`` or ``codes`` field with a ``vocabulary`` offers MagIC's controlled
values for that column (from :mod:`pmagpy_app_magic_tools.magic_metadata`, which reads the
vocabularies cached with PmagPy), after its own ``choices``.
"""
from __future__ import annotations

from typing import Dict, List, Sequence

import panel as pn

from pmagpy_app_magic_tools.convert_registry import Field, NAMING_CONVENTIONS
from .widgets import fold

WIDGET_WIDTH = 300
Z_WIDTH = 100             # the character count beside a naming-convention select


class Form:
    """Widgets for a sequence of Fields, and their values as one dict.

    Args:
        fields: what to ask, in order.
        values: starting values by field name, over the fields' defaults —
            what the analyst typed last time, say.
        width: each widget's width; the form wraps them in rows.
    """

    def __init__(self, fields: Sequence[Field] = (), values: Dict[str, object] = None, width: int = WIDGET_WIDTH):
        self.width = width
        self.box = pn.FlexBox(sizing_mode="stretch_width", gap="4px 18px")
        self.rest = pn.FlexBox(sizing_mode="stretch_width", gap="4px 18px")
        self.rest_card = fold(self.rest, title="More options", visible=False)
        self.widgets: Dict[str, pn.widgets.Widget] = {}
        self.extras: Dict[str, pn.widgets.Widget] = {}     # the Z count beside a naming select
        self.fields: List[Field] = []
        self.touched: set = set()                            # field names the analyst has set by hand
        self.slots: Dict[str, object] = {}                   # field name -> its object in the layout
        self._folded: List[Field] = []                       # the fields under "More options"
        self.set_fields(fields, values or {})

    def set_fields(self, fields: Sequence[Field], values: Dict[str, object] = None, first: Sequence[str] = None) -> None:
        """Rebuild the form for another set of fields, keeping values for names that carry over.

        ``first`` names the fields to show at once; the others, unless required or set by hand already, go
        under "More options", folded away. Without it all are shown.
        """
        values = dict(values or {})
        for f in self.fields:                     # what the analyst set carries over; an untouched default does
            if f.name in self.touched:            # not, since the next format may default the other way
                values.setdefault(f.name, self.value_of(f.name))
        self.fields = list(fields)
        self.widgets, self.extras = {}, {}
        items, rest = [], []
        for f in self.fields:
            # a field asked for only with some choice (Field.when) is not folded away: it matters when it shows
            shown = items if first is None or f.name in first or f.required or f.when or f.name in self.touched else rest
            start = values.get(f.name, f.default)
            w = self._widget(f, start)
            w.param.watch(lambda e, name=f.name: self.touched.add(name), "value")
            self.widgets[f.name] = w
            if f.kind == "naming":
                z = pn.widgets.IntInput(name="Z characters", value=_z_of(start), start=1, width=Z_WIDTH,
                                        visible=_needs_z(w.value), description=_z_help(w.value))
                self.extras[f.name] = z
                w.param.watch(lambda e, z=z: z.param.update(visible=_needs_z(e.new), description=_z_help(e.new)), "value")
                shown.append(pn.Row(w, z, width=self.width + 20, margin=0))     # one slot, like every other widget
            else:
                shown.append(w)
        # a field that applies only with another's value (Field.when) is shown only then
        self.slots = dict(zip((f.name for f in self.fields), self._slots(items, rest)))
        for name in {f.when[0] for f in self.fields if f.when and f.when[0] in self.widgets}:
            self.widgets[name].param.watch(lambda e: self._show_applicable(), "value")
        if len(rest) < 3:                         # not worth a fold
            items, rest = items + rest, []
        self.box.objects, self.rest.objects = items, rest
        self.rest_card.visible = bool(rest)
        self._folded = [f for f in self.fields if any(self.slots[f.name] is o for o in rest)]
        self._show_applicable()

    def _slots(self, items: list, rest: list) -> list:
        """The layout object of each field, in the order of ``self.fields`` (a naming select sits in a row)."""
        slots = []
        for f in self.fields:
            w = self.widgets[f.name]
            slots.append(next((o for o in items + rest if o is w or (isinstance(o, pn.Row) and w in o.objects)), w))
        return slots

    def applies(self, f: Field) -> bool:
        """Whether a field applies with the values in the form now (see ``Field.when``)."""
        if not f.when:
            return True
        name, wanted = f.when
        other = next((g for g in self.fields if g.name == name), None)
        if other is None:
            return True
        if not self.applies(other):
            return False
        value = self.value_of(name)
        if other.kind == "codes":
            return any(c in wanted for c in (value or ()))
        return value in wanted or str(value) in {str(w) for w in wanted}

    def _show_applicable(self) -> None:
        for f in self.fields:
            if f.when:
                self.slots[f.name].visible = self.applies(f)
        # the fold names the options in it that apply now
        folded = [f.label[:1].lower() + f.label[1:] if f.label[1:2].islower() else f.label
                  for f in self._folded if self.applies(f) and f.label[0] != "…"]
        title = ", ".join(folded)
        self.rest_card.title = ("More options: " + (title[:110] + " …" if len(title) > 110 else title)) if folded else "More options"

    def _widget(self, f: Field, start) -> pn.widgets.Widget:
        kw = dict(name=f.label + (" *" if f.required else ""), width=self.width, description=f.help or None)
        if f.kind == "bool" and f.choices:        # both ways named: "Keep replicate…" / "Average replicate…"
            options = {label: value for value, label in f.choices}
            return pn.widgets.Select(options=options, value=bool(start), **kw)
        if f.kind == "bool":
            return pn.widgets.Checkbox(name=f.label, value=bool(start), width=self.width, margin=(20, 10, 5, 10))
        if f.kind == "choice":
            options = {label: value for value, label in _choices(f)}
            if f.default is None:                    # no default: the blank line comes first, so a required choice is a choice
                options = {"—": "", **options}
            value = start if start in options.values() else next(iter(options.values()), None)
            return pn.widgets.Select(options=options, value=value, **kw)
        if f.kind == "codes":
            options = {label: value for value, label in _choices(f)}
            chosen = list(start) if isinstance(start, (list, tuple)) else ([c for c in str(start).split(":") if c] if start else [])
            # a code remembered from an earlier conversion that the list does not offer is offered too
            for code in chosen:
                if code not in options.values():
                    options[code] = code
            hint = "choose every protocol in the file" if f.name == "codelist" else "choose every code that applies"
            return pn.widgets.MultiChoice(options=options, value=chosen, placeholder=hint, **kw)
        if f.kind == "naming":
            # the select shows the pattern; the full wording of every convention is the tooltip
            options = {label: code for code, label in f.choices}
            options.update({f"{code} · {label.split(' — ')[0]}": code for code, label in NAMING_CONVENTIONS})
            legend = "\n".join(f"{code}: {label}" for code, label in NAMING_CONVENTIONS)
            code = str(start if start is not None else "1").split("-")[0]
            first = next(iter(options.values()))
            return pn.widgets.Select(options=options, value=code if code in options.values() else first,
                                     name=kw["name"], width=self.width - Z_WIDTH - 10,
                                     description=f"{f.help}\n{legend}" if f.help else legend)
        if f.kind == "int":
            return pn.widgets.IntInput(value=int(start) if start not in (None, "") else 0, **kw)
        if f.kind == "float" and start not in (None, ""):
            return pn.widgets.FloatInput(value=float(start), step=1, **kw)
        return pn.widgets.TextInput(value="" if start is None else str(start), placeholder="—" if f.kind == "float" else "", **kw)

    def reset(self, name: str) -> None:
        """Put a field back to its default, as if nobody had set it."""
        f = next(f for f in self.fields if f.name == name)
        w = self.widgets[name]
        if f.kind == "naming":
            w.value = str(f.default if f.default is not None else "1").split("-")[0]
            self.extras[name].value = _z_of(f.default)
        elif f.kind == "codes":
            w.value = list(f.default) if isinstance(f.default, (list, tuple)) else \
                [c for c in str(f.default).split(":") if c] if f.default else []
        elif f.kind == "bool":
            w.value = bool(f.default)
        elif f.kind == "int":
            w.value = int(f.default or 0)
        elif f.kind == "float" and f.default not in (None, ""):
            w.value = float(f.default)
        else:
            w.value = "" if f.default is None else f.default
        self.touched.discard(name)

    def value_of(self, name: str):
        w = self.widgets[name]
        f = next(f for f in self.fields if f.name == name)
        if f.kind == "naming":
            code = w.value
            return f"{code}-{self.extras[name].value}" if _needs_z(code) else code
        return w.value

    def values(self) -> Dict[str, object]:
        """Field name → value, ready for :func:`pmagpy_app_magic_tools.convert_registry.convert_files`."""
        return {name: self.value_of(name) for name in self.widgets}

    def missing(self) -> List[str]:
        """Labels of required fields left empty."""
        return [f.label for f in self.fields
                if f.required and self.applies(f) and self.value_of(f.name) in (None, "", [], ())]

    def panel(self) -> pn.Column:
        return pn.Column(self.box, self.rest_card, sizing_mode="stretch_width", margin=0)


def _choices(f: Field) -> tuple:
    """The (value, label) pairs a field offers: its own choices, then the vocabulary of its MagIC column."""
    if not f.vocabulary:
        return tuple(f.choices)
    from pmagpy_app_magic_tools import magic_metadata as mm
    table, name = f.vocabulary.split(".", 1)
    column = mm.column(table, name)
    own = {value for value, _ in f.choices}
    return tuple(f.choices) + tuple((v, v) for v in (column.vocabulary if column else ()) if v not in own)


def _needs_z(code) -> bool:
    return str(code) in ("4", "7")


def _z_help(code) -> str:
    """What Z counts under a convention: the characters in brackets."""
    if str(code) == "4":
        return "Number of characters in [YYY] of XXXX[YYY]: the sample, at the end of the name."
    if str(code) == "7":
        return "Number of characters in [XXX] of [XXX]YYY: the site, at the start of the name."
    return "Number of characters in brackets, for conventions 4 and 7."


def _z_of(start) -> int:
    text = str(start or "")
    return int(text.split("-")[1]) if "-" in text and text.split("-")[1].isdigit() else 1
